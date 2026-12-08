"""Small, scoped text tools for roles that do not need a shell."""

import os
import stat
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .config import PROTECTED, Project, SeatSpec

MAX_FILE = 64 * 1024
DIRECTORY_FLAGS = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY


@contextmanager
def directory_fd(root: Path, parts):
    fd = os.open(root, DIRECTORY_FLAGS)
    try:
        for part in parts:
            child = os.open(part, DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def file_path(project: Project, seat: SeatSpec, path: str, *, write: bool) -> Path:
    if not isinstance(path, str) or "\0" in path:
        raise ValueError("A repository-relative file path is required")
    relative = Path(path)
    if relative.is_absolute() or not relative.parts or ".." in relative.parts or PROTECTED.intersection(relative.parts):
        raise ValueError("Use an allowed repository-relative file path")
    absolute = project.repository / relative
    if absolute in (project.factory_path, project.project_path):
        raise ValueError("Authoritative configuration files are unavailable to seats")
    roots = seat.write if write else seat.read + seat.write
    if not any(absolute.is_relative_to(root) and absolute != root for root in roots):
        raise ValueError("Path is outside this seat's allowed directories")
    return relative


def read_file(project: Project, seat: SeatSpec, path: str) -> dict:
    relative = file_path(project, seat, path, write=False)
    try:
        with directory_fd(project.repository, relative.parts[:-1]) as directory:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(relative.name, flags, dir_fd=directory), "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError("Only regular UTF-8 files are available")
                content = stream.read(MAX_FILE + 1)
        if len(content) > MAX_FILE:
            raise ValueError("File exceeds the text tool's 64 KiB limit")
        return {"path": relative.as_posix(), "content": content.decode("utf-8")}
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"Cannot read repository file {relative}: {exc.strerror if isinstance(exc, OSError) else 'not UTF-8'}") from exc


def list_directory(project: Project, seat: SeatSpec, path: str) -> dict:
    relative = Path(path)
    if relative.is_absolute() or "\0" in path or ".." in relative.parts or PROTECTED.intersection(relative.parts):
        raise ValueError("Use an allowed repository-relative directory")
    absolute = project.repository / relative
    if not any(absolute.is_relative_to(root) for root in seat.read + seat.write):
        raise ValueError("Path is outside this seat's allowed directories")
    try:
        with directory_fd(project.repository, relative.parts) as directory, os.scandir(directory) as entries:
            visible = sorted(
                (entry.name + ("/" if entry.is_dir(follow_symlinks=False) else ""))
                for entry in entries
                if entry.name not in PROTECTED and not entry.is_symlink()
                and absolute / entry.name not in (project.factory_path, project.project_path)
                and (entry.is_dir(follow_symlinks=False) or entry.is_file(follow_symlinks=False))
            )
    except OSError as exc:
        raise ValueError(f"Cannot list repository directory {relative}: {exc.strerror}") from exc
    return {"path": relative.as_posix(), "entries": visible[:500], "truncated": len(visible) > 500}


def write_file(project: Project, seat: SeatSpec, path: str, content: str) -> dict:
    relative = file_path(project, seat, path, write=True)
    if not isinstance(content, str) or len(encoded := content.encode("utf-8")) > MAX_FILE:
        raise ValueError("File content must be UTF-8 text up to 64 KiB")
    try:
        with directory_fd(project.repository, relative.parts[:-1]) as directory:
            mode = 0o644
            try:
                existing = os.stat(relative.name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISREG(existing.st_mode):
                    raise ValueError("Only regular files can be replaced")
                mode = stat.S_IMODE(existing.st_mode) & 0o777
            temporary = f".tinyrig-{uuid4().hex}"
            fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(encoded)
                os.replace(temporary, relative.name, src_dir_fd=directory, dst_dir_fd=directory)
            finally:
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass
    except OSError as exc:
        raise ValueError(f"Cannot write repository file {relative}: {exc.strerror}") from exc
    return {"path": relative.as_posix(), "bytes": len(encoded)}
