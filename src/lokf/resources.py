"""Opt-in local resource checks; remote identifiers are never dereferenced."""
from __future__ import annotations

import errno
import fnmatch
import os
import posixpath
import re
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import unquote, urlsplit

from lokf.paths import legacy_paths, local_path


def resource_root(bundle_dir: Path) -> Path:
    """Nearest enclosing Git root, otherwise the bundle's parent directory."""
    bundle_dir = bundle_dir.resolve()
    return next((p for p in (bundle_dir, *bundle_dir.parents) if (p / '.git').exists()),
                bundle_dir.parent)


def legacy_root(bundle, root) -> Path:
    """The resource root an older bundle's checks use: the one named, else the default."""
    return Path(root).resolve() if root is not None else resource_root(bundle.root)


def project_root(bundle, root) -> Path | None:
    """The folder a 0.3 bundle's paths may leave the bundle root for, or None.

    The caller names it, and it must hold the bundle root. The bundle root
    itself gives None.
    """
    if root is None:
        return None
    bundle_root, root = bundle.root.resolve(), Path(root).resolve()
    if root == bundle_root:
        return None
    if not bundle_root.is_relative_to(root):
        raise ValueError(f'resource root {root} does not hold the bundle root {bundle_root}')
    return root


def leaving_path(bundle, concept, value: str) -> tuple[Path, bool] | None:
    """Where a relative path that leaves the bundle root points, as OKF 0.3 resolves it,
    and whether the value names a folder by its trailing slash.

    Percent escapes are decoded and dot segments removed; symbolic links are
    not yet followed. None for a path that stays in the bundle or starts at
    its root.
    """
    try:
        path = unquote(urlsplit(value).path, errors='strict')
    except (UnicodeError, ValueError):
        return None
    if not path or path.startswith('/') or '\0' in path or '\\' in path:
        return None
    name = posixpath.normpath(posixpath.join(posixpath.dirname(concept.concept_id + '.md'), path))
    if name != '..' and not name.startswith('../'):
        return None
    return Path(os.path.normpath(bundle.root.resolve() / name)), path.endswith(('/', '/.', '/..'))


def tracked_files(bundle, root):
    """The tracked-file index for a 0.3 bundle's checks, or None without a project root."""
    project = project_root(bundle, root)
    return TrackedFiles(project) if project else None


class TrackedFiles:
    """The files Git tracks in a resource root, listed once, on first use.

    *repository* is where Git lists them when the paths are checked in a copy
    of its work tree, as the managed writer's staging tree is.
    """

    def __init__(self, root: Path, repository: Path | None = None):
        self.root = root
        self.repository = repository or root
        self._names = None
        self._failure = None

    @property
    def listed(self) -> bool:
        """Whether a check has taken the listing."""
        return self._names is not None

    def names(self) -> set[str]:
        """The tracked files, named relative to the root with forward slashes."""
        return self._listing()[0]

    def find(self, target: Path, *, folder: bool = False) -> Path | None:
        """*target* with symbolic links followed, when Git tracks it in the root.

        Each component of *target* must be spelled as its folder lists it, so
        a case-insensitive file system cannot reach a link by another spelling.
        A folder counts when a tracked file under it exists, the root itself
        included, and is all a *folder* value accepts. Anything else gives
        None, whether it exists or not, so a check tells nothing of an
        untracked file.
        """
        if not target.is_relative_to(self.root) or not self._spelled(target):
            return None
        try:
            physical = target.resolve()
        except (OSError, RuntimeError):
            return None  # A symlink loop.
        if not physical.is_relative_to(self.root):
            return None
        files, folders = self._listing()
        name = physical.relative_to(self.root).as_posix()
        if name in folders and physical.is_dir():
            under = '' if name == '.' else name + '/'
            return physical if any(f.startswith(under) and (self.root / f).is_file() for f in files) else None
        if not folder and name in files and physical.is_file():
            return physical
        return None

    def _spelled(self, target: Path) -> bool:
        """Whether each component of *target* below the root is an entry of its folder, spelled so."""
        folder = self.root
        for component in target.relative_to(self.root).parts:
            try:
                with os.scandir(folder) as entries:
                    if not any(entry.name == component for entry in entries):
                        return False
            except (FileNotFoundError, NotADirectoryError):
                return False
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENAMETOOLONG):
                    return False
                raise
            folder = folder / component
        return True

    def _listing(self):
        if self._failure is not None:
            raise self._failure.with_traceback(None)
        if self._names is None:
            # The caller's Git environment, as a hook sets it, names another repository.
            env = {k: v for k, v in os.environ.items() if k not in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE')}
            try:
                # The repository's own config cannot start an fsmonitor hook.
                listing = subprocess.run(['git', '-c', 'core.fsmonitor=false', '-C', str(self.repository),
                                          'ls-files', '-z', '--recurse-submodules'],
                                         capture_output=True, check=True, timeout=60, env=env).stdout
            except (OSError, subprocess.SubprocessError) as exc:
                self._failure = exc
                raise
            files = {os.fsdecode(name) for name in listing.split(b'\0') if name}
            folders = {str(parent) for name in files for parent in PurePosixPath(name).parents}
            self._names = files, folders
        return self._names


def git_failure(exc) -> str:
    """The first line Git wrote about a failure, or the error itself."""
    if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
        return os.fsdecode(exc.stderr).strip().partition('\n')[0]
    return str(exc)


def kind_of(value: str, source: bool = True, *, uri_reference: bool = False) -> str:
    """How a resource value is read, for the passes that check local resources.

    ``uri``: a URI or CURIE, never fetched. ``scope``: a prose scope
    description, which a source or exclusion may carry when the value has
    whitespace and no ./, ../ or absolute prefix; a concept's own resource is
    always a path or identifier. ``windows``: a drive path, checkable on
    Windows only. ``pattern``: a glob a source or exclusion may name.
    ``path``: anything else, resolved inside the resource root.
    """
    if value.startswith('//'):
        return 'uri'
    windows_path = bool(PureWindowsPath(value).drive)
    if not windows_path and re.match(r'^[A-Za-z][A-Za-z0-9+.-]*:', value):
        return 'uri'
    explicit_path = value.startswith(('./', '../', '/', '.\\', '..\\')) or windows_path
    if source and any(c.isspace() for c in value) and not explicit_path:
        return 'scope'
    if windows_path and os.name != 'nt':
        return 'windows'
    pattern_path = value.partition('?')[0].partition('#')[0] if uri_reference else value
    if source and any(c in pattern_path for c in '*?['):
        return 'pattern'
    return 'path'


def check_resources(bundle, root: Path | None):
    """Yield (severity, message) for check resources."""
    for _, _, _, severity, message in resource_findings(bundle, root):
        yield severity, message


def _glob_matches(root, pattern, errors, boundary=None):
    """Expand only matching branches, retaining scan errors that Path.glob suppresses."""
    parts = Path(pattern).parts
    if sys.version_info < (3, 13) and any('**' in part and part != '**' for part in parts):
        raise ValueError("'**' can only be an entire path component")
    directories_only = sys.version_info >= (3, 11) and pattern.endswith((os.sep, os.altsep or os.sep))
    pending = [(root, 0)]
    # Multiple recursive components can reach the same directory and suffix.
    seen = set() if parts.count('**') > 1 else None
    while pending:
        path, i = pending.pop()
        if seen is not None:
            if (path, i) in seen:
                continue
            seen.add((path, i))
        try:
            if i == len(parts):
                if directories_only:
                    if stat.S_ISDIR(path.stat().st_mode):
                        yield path
                elif sys.version_info < (3, 12) and not any(c in parts[-1] for c in '*?['):
                    # Older pathlib follows a symlink when matching a literal last component.
                    path.stat()
                    yield path
                else:
                    path.lstat()
                    yield path
                continue
            part = parts[i]
            if not any(c in part for c in '*?['):
                pending.append((path / part, i + 1))
                continue
            if boundary is not None and not path.resolve().is_relative_to(boundary):
                yield path  # reported by _inspect_resource, without scanning it
                continue
            with os.scandir(path) as entries:
                if part == '**':
                    pending.append((path, i + 1))  # zero directories
                for entry in entries:
                    if part == '**':
                        if entry.is_dir(follow_symlinks=False):
                            pending.append((Path(entry.path), i))
                        elif i + 1 == len(parts) and sys.version_info >= (3, 13) and not directories_only:
                            pending.append((Path(entry.path), i + 1))
                    elif fnmatch.fnmatch(entry.name, part):
                        pending.append((Path(entry.path), i + 1))
        except (FileNotFoundError, NotADirectoryError):
            continue  # This branch cannot match.
        except OSError as exc:
            errors.append(exc)


def checked_path(bundle, concept, value, root):
    """Path for an explicit local check; legacy LOKF also supported repo-root paths."""
    path = local_path(bundle, concept, value)
    if legacy_paths(bundle):
        if path is None or (not value.startswith("/") and not path.exists()):
            # Preserve the historical opt-in check against --root for old bundles.
            return (root / unquote(urlsplit(value).path)).resolve()
    if path is None:
        raise ValueError(f"external or excluded path outside resource root {bundle.root}")
    return path


def _inspect_resource(root, path):
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        return f"resolves outside resource root {root}: {path}"
    try:
        mode = resolved.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        mode = 0
    if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        return f"names no file or directory: {path}"
    return None


def resource_findings(bundle, root: Path | None, stats: dict | None = None, *, tracked: TrackedFiles | None = None):
    """Yield located findings, preserving scope descriptions as warnings.

    Source and exclusion values containing whitespace need ./, ../ or an
    absolute path to be unambiguously local. Concept resource values are always identifiers or
    paths. Resolve symlinks before enforcing containment under the root. A 0.3
    bundle's *tracked* index, built once by the caller, serves both passes.
    """
    legacy = legacy_paths(bundle)
    tracked = None if legacy else tracked or tracked_files(bundle, root)
    root = legacy_root(bundle, root) if legacy else bundle.root.resolve()
    local = remote = unchecked = 0
    for concept in bundle.concepts:
        values = [('resource', '/resource', concept.data.get('resource'), False)]
        for name in ('computation', 'superseded_by'):
            if name != 'superseded_by' or concept.data.get('status') == 'deprecated':
                values.append((name, '/' + name, concept.data.get(name), False))
        for name in ('executor', 'attester'):
            obj = concept.data.get(name)
            if isinstance(obj, dict):
                values.append((f'{name}.resource', f'/{name}/resource', obj.get('resource'), False))
        # An exclusion names a material as a source does, scope descriptions included.
        for field in ('sources', 'exclusions'):
            values.extend((f'{field}[{i}].resource', f'/{field}/{i}/resource', entry.get('resource'), True)
                          for i, entry in _entries(concept, field))
        where = concept.path.relative_to(bundle.root).as_posix()
        for key, pointer, value, source in values:
            if not isinstance(value, str) or not value:
                continue  # Shape and required fields are checked by the schema.
            label = f'{bundle.iri(concept)}: `{key}`'
            kind = kind_of(value, source, uri_reference=not legacy)
            if kind == 'uri':
                remote += 1
                continue  # URI or CURIE, including explicitly scoped identifiers.
            if kind == 'scope':
                unchecked += 1
                yield 'resource.unchecked', where, pointer, 'WARNING', (f'{label} is an unchecked scope description: {value!r}; '
                                  'prefix a local path with ./ to check it')
                continue
            local += 1
            if kind == 'windows':
                yield 'resource.path', where, pointer, 'ERROR', f'{label} uses a Windows path that cannot be checked on this platform: {value!r}'
                continue
            # Only a concept's resource and its sources may name a project file.
            leaving = (leaving_path(bundle, concept, value) if tracked and kind == 'path'
                       and (key == 'resource' or key.startswith('sources[')) else None)
            if leaving is not None:
                target, folder = leaving
                try:
                    if tracked.find(target, folder=folder) is None:
                        yield 'resource.path', where, pointer, 'ERROR', f'{label} names no file Git tracks in resource root {tracked.repository}: {value!r}'
                except (OSError, subprocess.SubprocessError) as exc:
                    local -= 1
                    unchecked += 1
                    yield 'resource.unavailable', where, pointer, 'ERROR', f'{label} cannot list the files Git tracks in {tracked.repository}: {git_failure(exc)}'
                continue
            pattern = kind == 'pattern'
            search_root, pattern_value = root, value
            if pattern and not legacy:
                search_root = root if value.startswith('/') else concept.path.parent.resolve()
                pattern_value = value.lstrip('/')
            if pattern and (Path(pattern_value).anchor or value.startswith('\\') or '..' in Path(value).parts):
                yield 'resource.path', where, pointer, 'ERROR', f'{label} is a pattern reaching outside resource root {root}: {value!r}'
                continue
            errors = []
            try:
                paths = (sorted(_glob_matches(search_root, pattern_value, errors, root)) if pattern else
                         [checked_path(bundle, concept, value, root)])
                if not paths and not errors:
                    yield 'resource.path', where, pointer, 'ERROR', f'{label} matches no file or directory: {value!r} (under {root})'
                for path in paths:
                    try:
                        problem = _inspect_resource(root, path)
                    except OSError as exc:
                        errors.append(exc)
                        continue
                    if problem:
                        yield 'resource.path', where, pointer, 'ERROR', f'{label} {problem}'
            except OSError as exc:
                errors.append(exc)
            except (RuntimeError, ValueError) as exc:
                yield 'resource.path', where, pointer, 'ERROR', f'{label} cannot resolve {value!r}: {exc}'
            incomplete = False
            for exc in sorted(errors, key=str):
                code = 'resource.path' if exc.errno in (errno.ELOOP, errno.ENAMETOOLONG) else 'resource.unavailable'
                if code == 'resource.unavailable':
                    incomplete = True
                yield code, where, pointer, 'ERROR', f'{label} cannot inspect {value!r}: {exc}'
            if incomplete:
                local -= 1
                unchecked += 1

    if stats is not None:
        stats.update(local=local, remote=remote, unchecked=unchecked)


def _entries(concept, field: str) -> list[tuple[int, dict]]:
    """The mapping entries of a list field with their positions in it."""
    entries = concept.data.get(field) or []
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        return []
    return [(i, e) for i, e in enumerate(entries) if isinstance(e, dict)]

def _same_material(value) -> str | None:
    """*value* as a comparison key: ``./docs/a.md``, ``docs/a.md`` and
    ``docs/a.md/`` name one material."""
    if not isinstance(value, str) or not value.strip():
        return None
    key = value.strip()
    while key.startswith('./'):
        key = key[2:]
    return key.rstrip('/') or key


def exclusion_conflicts(bundle):
    """Yield (severity, message) for exclusion conflicts."""
    for _, _, _, severity, message in exclusion_findings(bundle):
        yield severity, message


def exclusion_findings(bundle):
    """Yield a warning for each material one concept lists both as a source
    and as an exclusion: it cannot be derived from and left out at once."""
    for concept in bundle.concepts:
        used = {_same_material(e.get('resource')) for _, e in _entries(concept, 'sources')}
        for i, entry in _entries(concept, 'exclusions'):
            key = _same_material(entry.get('resource'))
            if key is not None and key in used:
                yield "resource.exclusion_conflict", concept.path.relative_to(bundle.root).as_posix(), f"/exclusions/{i}/resource", 'WARNING', (f'{bundle.iri(concept)}: `exclusions[{i}].resource` is also '
                                  f'one of its sources: {entry.get("resource")!r}')
