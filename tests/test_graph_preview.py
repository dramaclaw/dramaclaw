from __future__ import annotations

import asyncio

import pytest

from novelvideo.graph_preview import (
    acquire_graph_preview_lock,
    acquire_graph_preview_lock_async,
    delete_graph_preview,
    graph_preview_path,
    load_graph_preview,
    release_graph_preview_lock,
    write_graph_preview,
)


def test_graph_preview_round_trip_and_replace(tmp_path):
    first = {
        "nodes": [{"id": "one"}],
        "edges": [],
        "total_nodes": 1,
        "total_edges": 0,
        "truncated": False,
    }
    second = {
        "nodes": [{"id": "two"}],
        "edges": [{"source": "two", "target": "two"}],
        "total_nodes": 1,
        "total_edges": 1,
        "truncated": True,
    }

    write_graph_preview(tmp_path, first)
    assert load_graph_preview(tmp_path)["nodes"] == [{"id": "one"}]

    write_graph_preview(tmp_path, second)
    loaded = load_graph_preview(tmp_path)
    assert loaded["nodes"] == [{"id": "two"}]
    assert loaded["schema_version"] == 1
    assert not list(tmp_path.glob("*.tmp"))


def test_graph_preview_missing_or_corrupt_is_cache_miss(tmp_path):
    assert load_graph_preview(tmp_path) is None

    graph_preview_path(tmp_path).write_text("{not-json", encoding="utf-8")
    assert load_graph_preview(tmp_path) is None

    graph_preview_path(tmp_path).write_text('{"nodes": {}}', encoding="utf-8")
    assert load_graph_preview(tmp_path) is None


def test_delete_graph_preview_is_idempotent(tmp_path):
    write_graph_preview(tmp_path, {"nodes": [], "edges": []})
    delete_graph_preview(tmp_path)
    delete_graph_preview(tmp_path)
    assert load_graph_preview(tmp_path) is None


@pytest.mark.asyncio
async def test_cancelled_async_lock_wait_does_not_leak_lock(tmp_path):
    held = acquire_graph_preview_lock(tmp_path)
    waiter = asyncio.create_task(acquire_graph_preview_lock_async(tmp_path))
    await asyncio.sleep(0.06)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    release_graph_preview_lock(held)

    acquired = await asyncio.wait_for(
        acquire_graph_preview_lock_async(tmp_path),
        timeout=1,
    )
    release_graph_preview_lock(acquired)


@pytest.mark.asyncio
async def test_shared_graph_readers_overlap_and_writer_waits(tmp_path):
    first_reader = await acquire_graph_preview_lock_async(tmp_path, shared=True)
    second_reader = await asyncio.wait_for(
        acquire_graph_preview_lock_async(tmp_path, shared=True),
        timeout=1,
    )

    writer = asyncio.create_task(acquire_graph_preview_lock_async(tmp_path))
    await asyncio.sleep(0.1)
    assert not writer.done()

    release_graph_preview_lock(first_reader)
    await asyncio.sleep(0.05)
    assert not writer.done()

    release_graph_preview_lock(second_reader)
    writer_lock = await asyncio.wait_for(writer, timeout=1)
    release_graph_preview_lock(writer_lock)
