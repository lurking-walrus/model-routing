"""Containment check for paths that arrive in HTTP requests."""

from __future__ import annotations

import os


def resolve_under(base: str | os.PathLike[str], raw: str) -> str:
    """Resolve ``raw`` against ``base`` and require the result to be ``base`` or below it.

    Symlinks and ``..`` are resolved before the comparison, and callers must use
    the returned path, never ``raw``.  Written with ``os.path.realpath`` and
    ``startswith`` because CodeQL's path-injection query recognizes that pair.
    """
    root = os.path.realpath(base)
    resolved = os.path.realpath(os.path.join(root, raw))
    if resolved == root:
        return root
    if not resolved.startswith(os.path.join(root, "")):
        raise ValueError(f"Path must stay under {root}")
    return resolved
