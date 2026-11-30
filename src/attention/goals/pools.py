"""Paths an agent may never read or write, whatever its grant says."""
from __future__ import annotations

from pathlib import Path


def protected_roots(repo, store) -> list[Path]:
    return [store.database.parent.resolve(), (repo.runtime_root / "commands").resolve(),
            (repo.runtime_root / "cli").resolve(), Path.home() / ".ssh", Path.home() / ".claude"]


def overlaps(left: Path, right: Path) -> bool:
    left, right = left.resolve(), right.resolve()
    return left.is_relative_to(right) or right.is_relative_to(left)
