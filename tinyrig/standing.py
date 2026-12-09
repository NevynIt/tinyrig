"""The operator's short list of standing authorizations for a project."""

import os
import stat
import tempfile
from pathlib import Path


FILENAME = "standing-authorizations.md"
MAX_BYTES = 2048


def read(state: Path) -> str:
    path = state / FILENAME
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return ""
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError(f"{FILENAME} must be a private regular file owned by the operator")
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or b"\0" in data:
        raise ValueError(f"{FILENAME} must be at most {MAX_BYTES} bytes of UTF-8 text")
    return data.decode("utf-8")


def write(state: Path, text: str) -> str:
    if not isinstance(text, str):
        raise ValueError("Provide the standing authorizations as text")
    text = text.strip().replace("\r\n", "\n")
    data = text.encode("utf-8")
    if len(data) > MAX_BYTES or b"\0" in data:
        raise ValueError(f"Standing authorizations must be at most {MAX_BYTES} bytes of UTF-8 text")
    with tempfile.NamedTemporaryFile(dir=state, prefix=".standing-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.replace(temporary, state / FILENAME)
        finally:
            temporary.unlink(missing_ok=True)
    return text
