"""Git checkout setup, scoped working-tree inspection, and local integration commits."""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .config import PROTECTED

GIT_PATH = "/usr/bin:/bin:/usr/local/bin"
GIT_OPTIONS = (
    "--literal-pathspecs", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
    "-c", "core.attributesFile=/dev/null", "-c", "core.splitIndex=false", "-c", "submodule.recurse=false",
    "-c", "diff.ignoreSubmodules=all", "-c", "credential.helper=", "-c", "protocol.allow=never",
)
GIT_ENV = {
    "PATH": GIT_PATH, "LC_ALL": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0",
    "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_AUTHOR_NAME": "TinyRig", "GIT_AUTHOR_EMAIL": "tinyrig@localhost",
    "GIT_COMMITTER_NAME": "TinyRig", "GIT_COMMITTER_EMAIL": "tinyrig@localhost",
}
REGULAR_MODES = {b"100644", b"100755"}
IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer")


def _git(repo: Path, *args: str, index: Path | None = None) -> bytes:
    env = GIT_ENV.copy()
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    try:
        completed = subprocess.run(
            ["git", *GIT_OPTIONS, *args], cwd=repo, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=15, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"Git {args[0]} could not run: {exc}") from exc
    if completed.returncode:
        reason = completed.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"Git {args[0]} failed: {reason or completed.returncode}")
    return completed.stdout


def _lines(output: bytes) -> list[str]:
    return [os.fsdecode(line) for line in output.split(b"\0") if line]


def _repository(repo: Path) -> Path:
    repo = repo.resolve()
    top = os.fsdecode(_git(repo, "rev-parse", "--show-toplevel").rstrip(b"\n"))
    if top != str(repo):
        raise ValueError("Git operations require the configured repository root")
    return repo


def clone(source: str, checkout: Path) -> None:
    result = subprocess.run(["git", "-c", "protocol.ext.allow=never", "clone", "--no-local",
                             "--no-recurse-submodules", "--", source, str(checkout)], check=False)
    if result.returncode:
        raise ValueError(f"Git clone exited with status {result.returncode}")


def init_checkout(repo: Path) -> None:
    if not (repo / ".git").exists():
        _git(repo, "init", "--quiet", "--initial-branch=main", "--template=", "--", str(repo))


def check_container_checkout(repo: Path) -> None:
    repo = _repository(repo)
    paths = _git(repo, "rev-parse", "--path-format=absolute", "--absolute-git-dir", "--git-common-dir").splitlines()
    git_dir, common = (Path(os.fsdecode(path)).resolve() for path in paths)
    if (not git_dir.is_relative_to(repo) or not common.is_relative_to(repo)
            or (common / "objects/info/alternates").exists()):
        raise ValueError("Git metadata is outside the mounted checkout. Use a standalone clone for the container.")


def _current(repo: Path) -> dict:
    try:
        ref = os.fsdecode(_git(repo, "symbolic-ref", "--quiet", "HEAD").rstrip(b"\n"))
        head = _git(repo, "rev-parse", "--verify", "HEAD^{commit}").strip().decode("ascii")
    except ValueError as exc:
        raise ValueError("Git operations require an existing commit on a named branch") from exc
    if not ref.startswith("refs/heads/"):
        raise ValueError("Git operations require a named local branch")
    return {"branch": ref.removeprefix("refs/heads/"), "head": head}


def current(repo: Path) -> dict:
    """Return the checked-out branch and revision for an operator's approval."""
    return _current(_repository(repo))


def _scope(scope: list[str]) -> list[str]:
    if not isinstance(scope, list) or not scope:
        raise ValueError("Git commits require explicit approved paths")
    paths = []
    for value in scope:
        if not isinstance(value, str) or "\0" in value:
            raise ValueError("Git scope must contain repository-relative paths")
        path = Path(value)
        if path.is_absolute() or not path.parts or ".." in path.parts or PROTECTED.intersection(path.parts):
            raise ValueError("Git scope must contain unprotected repository-relative paths")
        paths.append(path.as_posix())
    return list(dict.fromkeys(paths))


def _check_config(repo: Path) -> None:
    keys = [key.lower() for key in _lines(_git(repo, "config", "--null", "--name-only", "--list"))]
    if any(key.startswith(("filter.", "include.", "includeif.")) for key in keys):
        raise ValueError("Managed Git operations are unavailable with repository filters or configuration includes")


def status(repo: Path, scope: list[str]) -> dict:
    repo = _repository(repo)
    _check_config(repo)
    entries = _lines(_git(repo, "status", "--porcelain=v2", "-z", "--branch", "--no-renames",
                         "--ignore-submodules=all", "--untracked-files=all", "--", *scope))
    result = {"branch": None, "head": None, "changes": []}
    for entry in entries:
        if entry.startswith("# branch.head "):
            branch = entry.removeprefix("# branch.head ")
            result["branch"] = branch if branch != "(detached)" else None
        elif entry.startswith("# branch.oid "):
            head = entry.removeprefix("# branch.oid ")
            result["head"] = head if head != "(initial)" else None
        elif entry.startswith(("1 ", "u ")):
            fields = entry.split(" ", 8 if entry[0] == "1" else 10)
            result["changes"].append({"path": fields[-1], "status": fields[1]})
        elif entry.startswith("? "):
            result["changes"].append({"path": entry[2:], "status": "??"})
    return result


def _index_paths(repo: Path) -> tuple[Path, list[Path]]:
    _check_config(repo)
    arguments = [item for name in ("index", *IN_PROGRESS) for item in ("--git-path", name)]
    output = _git(repo, "rev-parse", "--path-format=absolute", *arguments)
    index, *operation_paths = [Path(path) for path in os.fsdecode(output).splitlines()]
    if not index.is_file() or index.is_symlink():
        raise ValueError("An ordinary Git index is required")
    return index, operation_paths


def _tree_paths(repo: Path, tree: str, scope: list[str]) -> dict[str, bytes]:
    entries = {}
    for entry in _git(repo, "ls-tree", "-r", "-z", "--full-tree", tree, "--", *scope).split(b"\0"):
        if entry:
            metadata, path = entry.split(b"\t", 1)
            entries[os.fsdecode(path)] = metadata.split(b" ", 1)[0]
    return entries


def _candidate(repo: Path, scope: list[str], parent: str, message: str, index: Path) -> tuple[str, list[str]]:
    tracked = _tree_paths(repo, parent, scope)
    if not tracked:
        raise ValueError("The approved scope contains no previously tracked Git files")
    if any(mode not in REGULAR_MODES or (repo / path).resolve() != repo / path
           or PROTECTED.intersection(Path(path).parts) for path, mode in tracked.items()):
        raise ValueError("Git commits support regular unprotected files within the approved paths")
    _git(repo, "read-tree", parent, index=index)
    _git(repo, "add", "--update", "--", *scope, index=index)
    tree = _git(repo, "write-tree", index=index).strip().decode("ascii")
    paths = _lines(_git(repo, "diff-tree", "-r", "--no-commit-id", "--no-renames", "--name-only",
                        "-z", parent, tree))
    if not paths:
        raise ValueError("There are no tracked changes within the approved Git scope")
    if not set(paths) <= tracked.keys() or any(mode not in REGULAR_MODES
                                              for mode in _tree_paths(repo, tree, paths).values()):
        raise ValueError("The candidate commit exceeds the approved Git scope")
    head = _git(repo, "commit-tree", tree, "-p", parent, "--no-gpg-sign", "-m", message).strip().decode("ascii")
    return head, paths


def commit(repo: Path, scope: list[str], expected: dict, message: str) -> dict:
    """Commit approved tracked changes without moving unrelated index entries."""
    if not isinstance(message, str) or not message.strip() or "\0" in message or len(message) > 16_384:
        raise ValueError("A nonempty Git commit message of at most 16,384 characters is required")
    scope = _scope(scope)
    repo = _repository(repo)
    if _current(repo) != expected:
        raise ValueError("The Git branch or HEAD changed since operator approval")
    index, operation_paths = _index_paths(repo)
    lock = index.with_name(index.name + ".lock")
    try:
        prepared = lock.open("xb")
    except OSError as exc:
        raise ValueError(f"Could not lock the Git index: {exc.strerror}") from exc

    updated_ref = False
    try:
        # Use a private index for the candidate and a copy for preserving unrelated staging.
        with prepared, tempfile.TemporaryDirectory(prefix="tinyrig-git-", dir=index.parent) as temp:
            scratch = Path(temp)
            branch, parent = expected["branch"], expected["head"]
            ref = f"refs/heads/{branch}"
            if any(path.exists() for path in operation_paths) or _git(repo, "ls-files", "--unmerged", "-z"):
                raise ValueError("Finish the in-progress Git operation before making a TinyRig commit")
            staged_changes = _git(repo, "diff-index", "--cached", "--no-renames", "--name-only", "-z",
                                  parent, "--", *scope)
            if staged_changes:
                raise ValueError("The approved Git scope already contains staged changes")
            head, paths = _candidate(repo, scope, parent, message, scratch / "candidate")
            staged = scratch / "staged"
            shutil.copyfile(index, staged)
            _git(repo, "reset", "--quiet", head, "--", *paths, index=staged)
            with staged.open("rb") as updated_index:
                shutil.copyfileobj(updated_index, prepared)
            prepared.flush()
            os.fsync(prepared.fileno())
            if _current(repo) != expected:
                raise ValueError("The Git branch or HEAD changed since operator approval")
            _git(repo, "update-ref", "-m", "tinyrig: scoped commit", "--no-deref", ref, head, parent)
            updated_ref = True
            os.replace(lock, index)
    except OSError as exc:
        if updated_ref:
            raise ValueError(f"Git committed {head}, but the prepared index could not be installed") from exc
        raise ValueError(f"Could not prepare the Git index: {exc.strerror}") from exc
    finally:
        if not updated_ref:
            lock.unlink(missing_ok=True)
    return {"branch": branch, "head": head, "paths": paths}
