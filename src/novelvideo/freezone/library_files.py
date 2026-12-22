"""Optional backing store for project media referenced by the asset library."""

from collections.abc import Callable
from pathlib import Path

_resolver: Callable[..., Path | str | None] | None = None


def register_library_resolver(resolver: Callable[..., Path | str | None] | None) -> None:
    global _resolver
    _resolver = resolver


def resolve_library_file(root: Path, path: Path, *, redirect: bool) -> Path | str | None:
    if _resolver is None:
        return None
    relative = path.relative_to(root.resolve()).as_posix()
    return _resolver(root, relative, redirect=redirect)


_mutate = _copy = _sync = None


def register_library_operations(*, mutate, copy, sync):
    global _mutate, _copy, _sync
    _mutate, _copy, _sync = mutate, copy, sync


async def mutate_library_entry(ctx, item_id, name=None):
    if _mutate:
        return await _mutate(ctx, item_id, name)
    if item_id.startswith("oss:"):
        from fastapi import HTTPException
        raise HTTPException(503, "Library service unavailable")
    return None


async def copy_library_reference(source, target, rel):
    if _copy:
        return await _copy(source, target, rel)
    return None


async def sync_library(ctx):
    if _sync:
        await _sync(ctx)
