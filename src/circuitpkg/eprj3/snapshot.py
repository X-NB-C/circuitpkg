"""Atomic snapshot and rollback guardrails for `.eprj3` folder projects."""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

from circuitpkg.eprj3.parser import resolve_eprj3_path


def create_snapshot(project_path: str | Path, snapshot_root: str | Path | None = None) -> Path:
    """Create a timestamped full backup copy of an `.eprj3` project folder before mutation."""
    project_root, _ = resolve_eprj3_path(project_path)
    base = Path(snapshot_root).resolve() if snapshot_root else project_root.parent / ".circuitpkg_snapshots"
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = base / f"{project_root.name}_{ts}"
    counter = 1
    while dest.exists():
        dest = base / f"{project_root.name}_{ts}_{counter}"
        counter += 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(project_root, dest)
    return dest


def restore_snapshot(snapshot_dir: str | Path, project_path: str | Path) -> Path:
    """Restore an `.eprj3` folder in-place from a snapshot without deleting the root folder itself."""
    snap = Path(snapshot_dir).resolve()
    if not snap.is_dir():
        raise FileNotFoundError(f"快照目录不存在: {snap}")
    project_root, _ = resolve_eprj3_path(project_path)

    # Overlay copy preserves the root directory handle in case EasyEDA Pro has it open
    shutil.copytree(snap, project_root, dirs_exist_ok=True)

    # Remove extra files added after the snapshot
    snap_rel_files = {p.relative_to(snap) for p in snap.rglob("*") if p.is_file()}
    for existing in list(project_root.rglob("*")):
        if existing.is_file() and existing.relative_to(project_root) not in snap_rel_files:
            existing.unlink()
    return project_root
