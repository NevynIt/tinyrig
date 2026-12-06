"""Exercise scoped integration commits in disposable Git repositories."""

import os
import subprocess

import pytest

from tinyrig import gitops


def git(repo, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.test",
               GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.test")
    return subprocess.check_output(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args], cwd=repo, env=env,
    )


def write(repo, name, text):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def repository(tmp_path):
    repo = tmp_path / "project"
    repo.mkdir()
    git(repo, "init", "--quiet", "-b", "main")
    for name in ("integration/assemble.py", "integration/obsolete.py", "docs/guide.txt"):
        write(repo, name, "original\n")
    git(repo, "add", ".")
    git(repo, "commit", "--quiet", "--no-gpg-sign", "-m", "Initial project")
    return repo


def test_scoped_commit_preserves_other_staged_and_worktree_changes(repository):
    repo = repository
    expected = gitops.current(repo)
    write(repo, "docs/guide.txt", "staged guide\n")
    write(repo, "docs/new.txt", "staged new file\n")
    git(repo, "add", "--", "docs")
    write(repo, "docs/guide.txt", "additional unstaged change\n")
    write(repo, "integration/assemble.py", "approved working edit\n")
    write(repo, "integration/untracked.py", "untracked content\n")
    (repo / "integration/obsolete.py").unlink()

    saved = gitops.commit(repo, ["integration"], expected, "Assemble accepted modules")

    assert saved == {
        "branch": "main", "head": gitops.current(repo)["head"],
        "paths": ["integration/assemble.py", "integration/obsolete.py"],
    }
    assert git(repo, "rev-parse", "HEAD^").decode().strip() == expected["head"]
    assert git(repo, "show", "HEAD:integration/assemble.py") == b"approved working edit\n"
    assert git(repo, "show", "HEAD:docs/guide.txt") == b"original\n"
    assert git(repo, "show", ":docs/guide.txt") == b"staged guide\n"
    assert git(repo, "show", ":docs/new.txt") == b"staged new file\n"
    assert git(repo, "diff", "--cached", "--name-only").splitlines() == [b"docs/guide.txt", b"docs/new.txt"]
    assert git(repo, "ls-files", "--others", "--exclude-standard").strip() == b"integration/untracked.py"
    assert (repo / "docs/guide.txt").read_text(encoding="utf-8") == "additional unstaged change\n"
    assert git(repo, "log", "-1", "--format=%an <%ae>").strip() == b"TinyRig <tinyrig@localhost>"


def test_approved_scope_with_staged_changes_is_preserved(repository):
    repo = repository
    expected = gitops.current(repo)
    write(repo, "integration/assemble.py", "operator staged version\n")
    write(repo, "docs/guide.txt", "unrelated staged change\n")
    git(repo, "add", "--", "integration", "docs")
    write(repo, "integration/assemble.py", "approved working edit\n")
    actual_index = (repo / ".git/index").read_bytes()

    with pytest.raises(ValueError, match="scope already contains staged changes"):
        gitops.commit(repo, ["integration"], expected, "Attempt scoped commit")

    assert gitops.current(repo) == expected
    assert (repo / ".git/index").read_bytes() == actual_index
    assert not (repo / ".git/index.lock").exists()
    assert (repo / "integration/assemble.py").read_text(encoding="utf-8") == "approved working edit\n"


def test_rejects_stale_branch_or_revision(repository):
    repo = repository
    expected = gitops.current(repo)
    write(repo, "integration/assemble.py", "approved change\n")
    git(repo, "switch", "--quiet", "-c", "other")
    with pytest.raises(ValueError, match="changed since operator approval"):
        gitops.commit(repo, ["integration"], expected, "Stale branch")
    assert gitops.current(repo) == {**expected, "branch": "other"}
    git(repo, "switch", "--quiet", "main")
    git(repo, "commit", "--quiet", "--allow-empty", "--no-gpg-sign", "-m", "Intervening commit")
    new = gitops.current(repo)
    with pytest.raises(ValueError, match="changed since operator approval"):
        gitops.commit(repo, ["integration"], expected, "Stale head")
    assert gitops.current(repo) == new


def test_compare_and_swap_rejects_concurrent_ref_move(repository, monkeypatch):
    repo = repository
    expected = gitops.current(repo)
    write(repo, "integration/assemble.py", "approved change\n")
    write(repo, "docs/guide.txt", "unrelated staging\n")
    git(repo, "add", "docs")
    actual_index = (repo / ".git/index").read_bytes()
    external = git(repo, "commit-tree", "HEAD^{tree}", "-p", expected["head"],
                   "-m", "Concurrent commit").decode().strip()
    call_git = gitops._git

    def race(repo, *args, **kwargs):
        if args[0] == "update-ref":
            git(repo, "update-ref", "refs/heads/main", external, expected["head"])
        return call_git(repo, *args, **kwargs)

    monkeypatch.setattr(gitops, "_git", race)
    with pytest.raises(ValueError, match="Git update-ref failed"):
        gitops.commit(repo, ["integration"], expected, "Competing commit")
    assert gitops.current(repo)["head"] == external
    assert (repo / ".git/index").read_bytes() == actual_index
    assert not (repo / ".git/index.lock").exists()


def test_hooks_and_signing_remain_disabled(repository, tmp_path, monkeypatch):
    repo = repository
    marker = tmp_path / "ran-an-external-program"
    hook = f"#!/bin/sh\ntouch '{marker}'\nexit 1\n"
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for name in ("pre-commit", "prepare-commit-msg", "post-commit", "reference-transaction", "signer"):
        program = write(hooks, name, hook)
        program.chmod(0o700)
    git(repo, "config", "core.hooksPath", str(hooks))
    git(repo, "config", "core.fsmonitor", str(hooks / "pre-commit"))
    git(repo, "config", "commit.gpgSign", "true")
    git(repo, "config", "gpg.program", str(hooks / "signer"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "outside-index"))
    write(repo, "integration/assemble.py", "approved\n")

    gitops.commit(repo, ["integration"], gitops.current(repo), "Scoped local commit")

    assert not marker.exists()
    assert not (tmp_path / "outside-index").exists()


def test_filters_and_untracked_paths_are_rejected(repository):
    repo = repository
    expected = gitops.current(repo)
    write(repo, "integration/untracked.py", "untracked\n")
    with pytest.raises(ValueError, match="no previously tracked"):
        gitops.commit(repo, ["integration/untracked.py"], expected, "Untracked commit")
    write(repo, "integration/assemble.py", "approved\n")
    git(repo, "config", "filter.injected.clean", "/bin/false")
    with pytest.raises(ValueError, match="filters or configuration includes"):
        gitops.commit(repo, ["integration"], expected, "Filtered commit")
    assert gitops.current(repo) == expected


def test_literal_scope_and_index_lock(repository):
    repo = repository
    filename = "integration/:(glob)*.txt"
    write(repo, filename, "initial\n")
    git(repo, "add", "integration")
    git(repo, "commit", "--quiet", "--no-gpg-sign", "-m", "Literal name")
    write(repo, filename, "approved\n")
    write(repo, "integration/assemble.py", "outside this approval\n")
    expected = gitops.current(repo)
    lock = write(repo, ".git/index.lock", "other Git operation")
    with pytest.raises(ValueError, match="Could not lock the Git index"):
        gitops.commit(repo, [filename], expected, "Locked index")
    assert lock.read_text(encoding="utf-8") == "other Git operation"
    lock.unlink()
    with pytest.raises(ValueError, match="unprotected repository-relative"):
        gitops.commit(repo, ["../project"], expected, "Escaping scope")

    result = gitops.commit(repo, [filename], expected, "Commit the literal file")

    assert result["paths"] == [filename]
    assert git(repo, "show", "HEAD:integration/assemble.py") == b"original\n"
