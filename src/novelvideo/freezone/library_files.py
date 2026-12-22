"""Optional backing store for project media referenced by the asset library."""

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

_resolver: Callable[..., Path | str | None] | None = None
_delivery_resolver: Callable[..., Path | str | None] | None = None
_scope_factory: Callable[[], AbstractContextManager] = nullcontext


def register_library_file_scope(factory: Callable[[], AbstractContextManager]) -> None:
    global _scope_factory
    _scope_factory = factory


def library_file_scope() -> AbstractContextManager:
    """Keep materialized library files in use until the caller finishes reading."""
    return _scope_factory()


def register_library_resolver(resolver: Callable[..., Path | str | None] | None) -> None:
    global _resolver, _delivery_resolver, _scope_factory
    _scope_factory = nullcontext
    _resolver = resolver
    _delivery_resolver = None


def register_library_delivery_resolver(resolver: Callable[..., Path | str | None]) -> None:
    """Install support for signed thumbnail and attachment requests."""
    global _delivery_resolver
    _delivery_resolver = resolver


def resolve_library_file(
    root: Path, path: Path, *, redirect: bool, signed_params: dict[str, str] | None = None
) -> Path | str | None:
    if _resolver is None:
        return None
    relative = path.relative_to(root.resolve()).as_posix()
    if redirect and signed_params and _delivery_resolver is not None:
        return _delivery_resolver(root, relative, redirect=True, signed_params=signed_params)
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
    if rel.startswith("freezone/_oss/"):
        from fastapi import HTTPException

        raise HTTPException(503, "Library reference service unavailable")
    return None


async def sync_library(ctx):
    if _sync:
        await _sync(ctx)
