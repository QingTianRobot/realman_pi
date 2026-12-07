"""Atomic config-file replacement that keeps the original owner and permissions."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import tempfile


def _copy_ownership(source: os.stat_result, target: Path) -> None:
    os.chmod(target, stat.S_IMODE(source.st_mode))
    try:
        # The node runs as root in the container while the host user owns config/ros.
        os.chown(target, source.st_uid, source.st_gid)
    except PermissionError:
        pass


def atomic_write_text(target: str | Path, text: str, *, backup: bool = True) -> Path | None:
    """Replace ``target`` with ``text`` atomically; return the ``.bak`` path when one was made.

    A temporary file is created next to the target (mode 0600 by default), so the original
    file's mode and owner are copied onto it before the rename; the backup gets them too. A new
    file gets 0664 and the directory's owner.
    """
    path = Path(target)
    original = path.stat() if path.is_file() else None
    backup_path: Path | None = None
    if backup and original is not None:
        backup_path = path.with_suffix(path.suffix + ".bak")
        shutil.copy2(path, backup_path)
        _copy_ownership(original, backup_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as stream:
            stream.write(text)
            stream.flush()
            temp_path = Path(stream.name)
        if original is not None:
            _copy_ownership(original, temp_path)
        else:
            directory = path.parent.stat()
            os.chmod(temp_path, 0o664)
            try:
                os.chown(temp_path, directory.st_uid, directory.st_gid)
            except PermissionError:
                pass
        temp_path.replace(path)
        temp_path = None
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return backup_path
