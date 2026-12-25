"""OKF §6 resolution across RDF, export, proposals and local file checks."""
import json
import shutil
import subprocess

import pytest
from rdflib import Graph, URIRef
from rdflib.namespace import DCTERMS

from lokf import load_bundle, rdf
from lokf.export import to_cytoscape
from lokf.excerpts import check_excerpts
from lokf.paths import local_path
from lokf.resources import check_resources


def write(root, name, front="type: Note", body=""):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{front}\n---\n{body}", encoding="utf-8")
    return path


def test_resolved_edges_match_across_graph_projections(tmp_path):
    write(tmp_path, "index.md", 'okf_version: "0.3"')
    write(tmp_path, "other.md")  # same name at bundle root and in the subdirectory
    write(tmp_path, "notes/other.md", "type: Note\nid: urn:example:other")
    write(tmp_path, "notes/2026 #50% é.md")
    write(tmp_path, "code.md", "type: Reference\nid: local-code")
    write(tmp_path, "notes/foot.md")
    write(tmp_path, "notes/image.md")
    write(tmp_path, "notes/snippet.md")
    write(tmp_path, "notes/old.md", (
        "type: Note\nstatus: deprecated\nsuperseded_by: other.md#revision\n"
        'sources: [{resource: "2026%20%2350%25%20%C3%A9.md#details"}]\n'
        "executor: {resource: /code.md}\n"
    ), (
        "A [root link](/other.md), a [reference][term], a missing [file](none.md), "
        "a reference to a directory [not a file](other.md/), and "
        "an ![image](image.md). `[a code example](snippet.md)`. A footnote.[^one]\n\n"
        "[term]: other.md#meaning\n[^one]: foot.md\n"
    ))
    bundle = load_bundle(tmp_path)
    old = bundle.get("notes/old")
    base = tmp_path.resolve().as_uri() + "/"
    iri = URIRef(base + "notes/old")
    replacement = URIRef("urn:example:other")
    expected = {
        URIRef(base + "other"), replacement, URIRef(base + "local-code"),
        URIRef(base + "notes/2026%20%2350%25%20%C3%A9"),
    }
    exported = Graph().parse(data=json.dumps(bundle.to_jsonld()), format="json-ld")
    assert bundle.graph().isomorphic(exported)
    for graph in (bundle.graph(), rdf.graph_of(old.path), exported):
        assert set(graph.objects(iri, DCTERMS.relation)) == expected
        assert set(graph.objects(iri, DCTERMS.isReplacedBy)) == {replacement}
    display = to_cytoscape(bundle)
    assert {e["data"]["target"] for e in display["edges"]
            if e["data"]["predicate"] == "dcterms:relation"} == set(map(str, expected))
    assert not display["external_edges"]
    assert old.data["superseded_by"] == "other.md#revision"


@pytest.mark.parametrize("version,fallback", [(None, True), ("0.2", True), ("0.3", False), ("1.0", False)])
def test_root_retry_only_for_legacy_path_fields(tmp_path, version, fallback):
    if version:
        write(tmp_path, "index.md", f'okf_version: "{version}"')
    write(tmp_path, "target.md")
    write(tmp_path, "group/source.md", "type: Note\ncomputation: target.md", "[body](target.md)")
    b = load_bundle(tmp_path)
    src = b.get("group/source")
    target = tmp_path / "target.md"
    assert (local_path(b, src, "target.md") == target) is fallback
    assert local_path(b, src, "target.md", path_field=False) == tmp_path / "group" / "target.md"
    write(tmp_path, "group/target.md")
    assert local_path(b, src, "target.md") == tmp_path / "group" / "target.md"


def test_replacement_requires_deprecated_and_a_concept(tmp_path):
    write(tmp_path, "new.md")
    write(tmp_path, "live.md", "type: Note\nsuperseded_by: new.md")
    write(tmp_path, "expired.md", "type: Note\nstatus: deprecated\nsuperseded_by: missing.md")
    write(tmp_path, "retired.md", "type: Note\nstatus: deprecated\nsuperseded_by: doi:10.1/new")
    b = load_bundle(tmp_path)
    assert list(b.graph().subject_objects(DCTERMS.isReplacedBy)) == [
        (URIRef(b.iri(b.get("retired"))), URIRef("doi:10.1/new"))]
    assert b.dangling_refs() == [("expired", "superseded_by", "missing.md")]
    edges = to_cytoscape(b)
    assert not edges["edges"]
    assert [e["data"]["target"] for e in edges["external_edges"]] == ["doi:10.1/new"]


def test_resource_and_excerpt_checks_share_the_bundle_boundary(tmp_path):
    root = tmp_path / "kb"
    write(root, "index.md", 'okf_version: "0.3"')
    write(root, "notes/c.md", (
        "type: Note\nsources:\n"
        "  - {resource: ./proof%20file.txt, excerpt: near}\n"
        '  - {resource: "/proof%20file.txt#intro", excerpt: root}\n'
        "  - {resource: /outside.txt, excerpt: external}\n"
    ))
    (root / "proof file.txt").write_text("root")
    (root / "notes/proof file.txt").write_text("near")
    outside = tmp_path / "secret.txt"
    outside.write_text("external")
    (root / "outside.txt").symlink_to(outside)
    b = load_bundle(root)
    for findings in (check_resources(b, tmp_path), check_excerpts(b, tmp_path)):
        [(severity, message)] = findings
        assert severity == "ERROR" and "outside" in message
    wrong_case = local_path(b, b.get("notes/c"), "/PROOF%20FILE.txt")
    assert wrong_case is None or not wrong_case.exists()
    assert local_path(b, b.get("notes/c"), "%2e%2e/%2e%2e/secret.txt") is None
    assert local_path(b, b.get("notes/c"), "file://" + str(outside)) is None


needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def project(repo, *, git=True):
    """A project whose 0.3 bundle in .lokf/knowledge names the project's files."""
    bundle = repo / ".lokf" / "knowledge"
    write(bundle, "index.md", 'okf_version: "0.3"')
    write(repo, "docs/guide.md", body="Run make.\n")
    if git:
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "docs"], check=True)
    return bundle


@needs_git
def test_a_03_bundle_checks_tracked_project_files_inside_root(tmp_path):
    from lokf.validation import validate_bundle

    bundle = project(tmp_path)
    write(bundle, "guides/build.md", (
        "type: Note\nresource: ../../../docs\nsources:\n"
        "  - {id: guide, resource: '../../../docs/guide.md#run', excerpt: Run make.}\n"
    ))
    report = validate_bundle(bundle, check_resources=True, check_excerpts=True, root=tmp_path)
    assert report.outcome == "valid", report.diagnostics
    assert report.resources["local"] == 2 and report.excerpts["local"] == 1
    # Without a root, a 0.3 bundle is checked inside its own root.
    for root in (None, bundle):
        report = validate_bundle(bundle, check_resources=True, check_excerpts=True, root=root)
        assert [d["message"].partition(": ")[2] for d in report.diagnostics] == [
            "`resource` cannot resolve '../../../docs': external or excluded path outside resource root " + str(bundle),
            "`sources[0].resource` cannot resolve '../../../docs/guide.md#run': external or excluded path "
            "outside resource root " + str(bundle),
            "`sources[0].excerpt` ('Run make.') cannot resolve '../../../docs/guide.md#run': external or "
            "excluded path outside resource root " + str(bundle),
        ]


@needs_git
def test_a_project_path_names_one_file_git_tracks(tmp_path):
    from lokf.validation import validate_bundle

    bundle = project(tmp_path)
    (tmp_path / ".env").write_text("TOKEN=secret")
    (tmp_path / "notes.txt").write_text("untracked")
    (tmp_path / "empty").mkdir()
    (tmp_path / "link.md").symlink_to(tmp_path / ".env")
    subprocess.run(["git", "-C", str(tmp_path), "add", "link.md"], check=True)
    leaving = ["../../../.env", "../../../notes.txt", "../../../missing.txt", "../../../link.md",
               "../../../.git/config", "../../../empty/"]
    write(bundle, "guides/build.md", "type: Note\nresource: docs/guide.md\nsources:\n" + "".join(
        f"  - {{resource: '{value}', excerpt: TOKEN}}\n" for value in leaving)
        + "  - {resource: /../../docs/guide.md}\n")
    report = validate_bundle(bundle, check_resources=True, check_excerpts=True, root=tmp_path)
    tracked = [d for d in report.diagnostics if "Git tracks" in d["message"]]
    # A file that exists untracked reads the same as a missing one, in each pass.
    assert [d["message"].rpartition(" in resource root ")[2] for d in tracked] == [
        f"{tmp_path}: {value!r}" for _ in ("resources", "excerpts") for value in leaving]
    assert all("names no file Git tracks" in d["message"] for d in tracked)
    rest = [(d["field"], d["message"].rpartition("` ")[2]) for d in report.diagnostics if d not in tracked]
    assert rest == [
        # A bare path resolves beside its concept and is not tried from the root.
        ("/resource", "names no file or directory: " + str(bundle / "guides" / "docs" / "guide.md")),
        # A path that starts at the bundle root stays in the bundle.
        ("/sources/6/resource", "cannot resolve '/../../docs/guide.md': external or excluded path "
                                "outside resource root " + str(bundle)),
    ]
    assert "secret" not in json.dumps(report.diagnostics)


@needs_git
def test_only_a_resource_or_source_leaves_the_bundle(tmp_path):
    bundle = project(tmp_path)
    write(bundle, "run.md", (
        "type: Note\nresource: ../../docs/guide.md\nsources: [{resource: ../../docs/guide.md}]\n"
        "computation: ../../docs/guide.md\nexecutor: {resource: ../../docs/guide.md}\n"
        "attester: {resource: ../../docs/guide.md}\nexclusions: [{resource: ../../docs/guide.md}]\n"
    ))
    findings = [message.partition("`")[2].partition("`")[0] for _, message in
                check_resources(load_bundle(bundle), tmp_path)]
    assert findings == ["computation", "executor.resource", "attester.resource", "exclusions[0].resource"]


def test_an_unrelated_root_is_reported_before_schema_warnings(tmp_path):
    from lokf.validation import validate_bundle

    bundle = project(tmp_path, git=False)
    write(bundle, "c.md", "type: Note\nsources: [{excerpt: no resource}]")  # an incomplete entry: a warning
    report = validate_bundle(bundle, check_resources=True, root=tmp_path / "docs", max_diagnostics=1)
    assert report.exit_code == 2 and [d["code"] for d in report.diagnostics] == ["input.root"]
    assert report.checks["input"] == "unavailable" and report.checks["resources"] == "skipped"


def test_a_03_resource_root_must_hold_the_bundle_and_a_work_tree(tmp_path, monkeypatch):
    from lokf.validation import validate_bundle

    import lokf.resources

    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    bundle = project(tmp_path, git=False)
    write(bundle, "c.md", "type: Note\nsources:\n" + "  - {resource: ../../docs/guide.md, excerpt: Run make.}\n" * 2)
    report = validate_bundle(bundle, check_resources=True, root=tmp_path / "docs")
    assert report.exit_code == 2 and report.diagnostics[0]["code"] == "input.root"
    runs = []
    run = lokf.resources.subprocess.run
    monkeypatch.setattr(lokf.resources.subprocess, "run", lambda *a, **k: runs.append(a) or run(*a, **k))
    report = validate_bundle(bundle, check_resources=True, check_excerpts=True, root=tmp_path)
    assert report.outcome == "incomplete"
    assert [d["code"] for d in report.diagnostics] == ["resource.unavailable"] * 2 + ["excerpt.unavailable"] * 2
    assert "not a git repository" in report.diagnostics[0]["message"]
    assert len(runs) == 1  # one listing serves both passes


@needs_git
def test_a_project_path_names_a_folder_by_its_slash_and_may_follow_a_tracked_link(tmp_path):
    from lokf.validation import validate_bundle

    bundle = project(tmp_path)
    (tmp_path / "link.md").symlink_to(tmp_path / "docs" / "guide.md")
    subprocess.run(["git", "-C", str(tmp_path), "add", "link.md"], check=True)
    passing = ["../../../docs/", "../../..", "../../../link.md"]
    write(bundle, "guides/build.md", "type: Note\nsources:\n" + "".join(
        f"  - {{resource: '{value}'}}\n" for value in passing + ["../../../docs/guide.md/"]))
    report = validate_bundle(bundle, check_resources=True, root=tmp_path)
    assert [d["field"] for d in report.diagnostics] == ["/sources/3/resource"]
    assert "names no file Git tracks" in report.diagnostics[0]["message"]
    assert report.resources["local"] == 4


@needs_git
def test_a_folder_counts_when_a_tracked_file_under_it_exists(tmp_path):
    from lokf.validation import validate_bundle

    bundle = project(tmp_path)
    write(bundle, "build.md", "type: Note\nsources: [{resource: ../../docs/}, {resource: ../..}]")
    guide = tmp_path / "docs" / "guide.md"
    guide.unlink()  # Git lists the file until the deletion is staged.
    report = validate_bundle(bundle, check_resources=True, root=tmp_path)
    assert [d["field"] for d in report.diagnostics] == ["/sources/0/resource", "/sources/1/resource"]
    assert all("names no file Git tracks" in d["message"] for d in report.diagnostics)
    guide.write_text("Run make.\n")
    assert validate_bundle(bundle, check_resources=True, root=tmp_path).outcome == "valid"


@needs_git
def test_a_project_path_is_spelled_as_its_folder_lists_it(tmp_path):
    from lokf.validation import validate_bundle

    bundle = project(tmp_path)
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "AGENTS.md").write_text("Run make.\n")
    (tmp_path / "web" / "CLAUDE.md").symlink_to("AGENTS.md")
    subprocess.run(["git", "-C", str(tmp_path), "add", "web"], check=True)
    write(bundle, "build.md", "type: Note\nsources:\n"
          "  - {resource: ../../web/CLAUDE.md, excerpt: Run make.}\n"
          "  - {resource: ../../web/claude.md, excerpt: Run make.}\n")
    report = validate_bundle(bundle, check_resources=True, check_excerpts=True, root=tmp_path)
    # A case-insensitive file system would follow the link under the second spelling too.
    assert [d["field"] for d in report.diagnostics] == ["/sources/1/resource", "/sources/1/excerpt"]
    assert all("names no file Git tracks" in d["message"] for d in report.diagnostics)
    assert report.resources["local"] == 2


def test_both_check_apis_default_the_root(tmp_path):
    (tmp_path / ".git").mkdir()  # the default legacy root is the enclosing repository
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("Run make.\n")
    legacy = tmp_path / "legacy"
    write(legacy, "c.md", "type: Note\nsources: [{resource: docs/guide.md, excerpt: Run make.}]")
    b = load_bundle(legacy)
    assert list(check_resources(b, None)) == [] and list(check_excerpts(b, None)) == []
    current = tmp_path / "current"
    write(current, "index.md", 'okf_version: "0.3"')
    write(current, "c.md", "type: Note\nsources: [{resource: ../docs/guide.md, excerpt: Run make.}]")
    b = load_bundle(current)
    for findings in (check_resources(b, None), check_excerpts(b, None)):
        (severity, message), = findings
        assert severity == "ERROR" and f"outside resource root {current}" in message


@needs_git
def test_the_root_may_be_a_folder_of_the_repository_whatever_the_hook_environment(tmp_path, monkeypatch):
    from lokf.validation import validate_bundle

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    folder = tmp_path / "project"
    bundle = project(folder, git=False)
    subprocess.run(["git", "-C", str(tmp_path), "add", "project/docs"], check=True)
    write(bundle, "build.md", "type: Note\nsources: [{resource: ../../docs/guide.md, excerpt: Run make.}]")
    # A Git hook names its own repository and index; the listing comes from the root.
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nowhere"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "nowhere" / "index"))
    report = validate_bundle(bundle, check_resources=True, check_excerpts=True, root=folder)
    assert report.outcome == "valid", report.diagnostics
    assert report.resources["local"] == 1 and report.excerpts["local"] == 1


@needs_git
def test_a_project_path_may_name_a_file_of_a_submodule(tmp_path):
    from lokf.validation import validate_bundle

    upstream = tmp_path / "upstream"
    upstream.mkdir()
    subprocess.run(["git", "init", "-q", str(upstream)], check=True)
    (upstream / "f.txt").write_text("Run make.\n")
    subprocess.run(["git", "-C", str(upstream), "add", "f.txt"], check=True)
    subprocess.run(["git", "-C", str(upstream), "-c", "user.name=t", "-c", "user.email=t@example.org",
                    "commit", "-qm", "init"], check=True)
    repo = tmp_path / "repo"
    bundle = project(repo)
    subprocess.run(["git", "-C", str(repo), "-c", "protocol.file.allow=always", "submodule", "add", "-q",
                    str(upstream), "vendor"], check=True)
    write(bundle, "build.md", "type: Note\nsources: [{resource: ../../vendor/f.txt, excerpt: Run make.}]")
    report = validate_bundle(bundle, check_resources=True, check_excerpts=True, root=repo)
    assert report.outcome == "valid", report.diagnostics
    assert report.excerpts["local"] == 1


def test_no_namespace_bundle_supports_shacl_and_multiple_replacements(tmp_path):
    from lokf.validation import validate_bundle

    write(tmp_path, "index.md", 'okf_version: "0.3"')
    write(tmp_path, "group/old.md", (
        "type: Document\ntitle: Old\nstatus: deprecated\nsuperseded_by: new.md\n"
        "isReplacedBy: [group/second]"
    ))
    write(tmp_path, "group/new.md", "type: Document\ntitle: New")
    write(tmp_path, "group/second.md", "type: Document\ntitle: Second")
    b = load_bundle(tmp_path)
    assert len(set(b.graph().objects(URIRef(b.iri(b.get("group/old"))), DCTERMS.isReplacedBy))) == 2
    report = validate_bundle(tmp_path, shacl=True, check_refs=True)
    assert report.checks["shacl"] == "passed", report.diagnostics
    assert report.checks["refs"] == "passed", report.diagnostics


def test_registry_routes_encoded_filenames(tmp_path):
    from lokf.registry import Registry, entry_for_bundle

    base = "https://kb.example/"
    write(tmp_path, "index.md", f"base_iri: {base}")
    write(tmp_path, "items/é #%25.md")
    entry = entry_for_bundle(tmp_path)
    entry.source_base = "https://src.example/"
    registry = Registry(path=tmp_path / "reg.yaml", repos=[entry])
    uri = base + "items/%C3%A9%20%23%2525"
    record = registry.resolve(uri)
    assert record.concept_id == "items/é #%25"
    assert record.source_url == "https://src.example/items/%C3%A9%20%23%2525.md"


@pytest.mark.parametrize("base", ["https://example.org/kb#", "https://example.org/kb/"])
def test_resource_fragment_survives_export(tmp_path, base):
    from rdflib import Literal
    from rdflib.namespace import XSD
    from typer.testing import CliRunner
    from lokf.cli import app

    root = tmp_path / "kb"
    write(root, "index.md", f'okf_version: "0.3"\nbase_iri: "{base}"')
    write(root, "notes/claim.md", 'type: Note\nsources: [{id: cite, resource: "/proof.md?view=full#passage"}]')
    write(root, "proof.md", body="# Passage\n")
    out = tmp_path / "export"
    runner = CliRunner()
    validation = runner.invoke(app, ["validate", str(root), "--check-resources"])
    assert validation.exit_code == 0, validation.output
    result = runner.invoke(app, ["export", str(root), "-d", str(out)])
    assert result.exit_code == 0, result.output
    resource = "https://example.org/kb/proof.md?view=full#passage"
    graph = Graph().parse(out / "graph.nt", format="nt")
    jsonld = Graph().parse(out / "concepts.jsonld", format="json-ld")
    assert graph.isomorphic(jsonld)
    predicate = URIRef("http://schema.org/url")
    assert set(graph.objects(None, predicate)) == {Literal(resource, datatype=XSD.anyURI)}
    assert (URIRef(base + "notes/claim"), DCTERMS.relation, URIRef(base + "proof")) in graph
