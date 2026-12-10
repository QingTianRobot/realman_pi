"""Runaway-session guards and the lifecycle request log line; no ROS imports.

Three unlimited sessions in a row (2026-12-08..10) were started by a caller the recorder
never logged and ran until the disk was full. The recorder now logs every lifecycle
request with its parameters and the nodes holding a /recording/manage client, caps every
session at ``max_session_sec`` and stops it when free disk space falls below a floor.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

COMMAND_NAMES = {0: "START", 1: "STOP", 2: "ADOPT", 3: "DISCARD", 4: "PREPARE", 5: "ADOPT_ALL"}
_GOAL_COMMANDS = {"START", "PREPARE"}


def effective_duration_sec(requested_sec: int, max_session_sec: int) -> tuple[int, bool]:
    """Return the countdown the recorder enforces and whether the session limit shortened it.

    ``0`` means unlimited for both arguments; a positive ``max_session_sec`` turns an
    unlimited or longer request into that limit.
    """
    requested = max(0, int(requested_sec))
    limit = max(0, int(max_session_sec))
    if limit and (requested == 0 or requested > limit):
        return limit, True
    return requested, False


def low_disk_stop_reason(*, free_bytes: int, stop_free_space_bytes: int) -> str | None:
    """Return why a running session must stop for disk space, or None while it may go on."""
    floor = int(stop_free_space_bytes)
    if floor <= 0 or int(free_bytes) >= floor:
        return None
    return f"free disk space {int(free_bytes) / 1e9:.1f} GB is below the {floor / 1e9:.1f} GB stop floor"


def describe_request(request: Any, clients: Iterable[str]) -> str:
    """One log line naming a ManageRecording request, its parameters and the visible callers."""
    command = int(getattr(request, "command", -1))
    name = COMMAND_NAMES.get(command, f"command {command}")
    parts = [f"recording service {name}"]
    session_id = str(getattr(request, "session_id", "") or "")
    if session_id:
        parts.append(f"session_id={session_id}")
    if name in _GOAL_COMMANDS:
        duration = int(getattr(request, "duration_sec", 0))
        parts.append(f"profile={str(getattr(request, 'profile', ''))!r}")
        parts.append(f"task={str(getattr(request, 'task', ''))!r}")
        parts.append(f"duration_sec={duration}" + (" (unlimited)" if duration == 0 else ""))
        parts.append(f"record_cameras={'true' if getattr(request, 'record_cameras', False) else 'false'}")
        start_at = int(getattr(request, "start_at_walltime_ns", 0))
        if start_at:
            parts.append(f"start_at_walltime_ns={start_at}")
    names = sorted(clients)
    parts.append(f"clients=[{', '.join(names) if names else 'none visible'}]")
    return " ".join(parts)
