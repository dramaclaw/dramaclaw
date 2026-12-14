async def test_store_close_only_releases_owned_sqlite_store():
    from novelvideo.cognee.store import CogneeStore

    calls = []

    class FakeSQLiteStore:
        async def close(self):
            calls.append("sqlite.close")

    store = CogneeStore.__new__(CogneeStore)
    store._owns_sqlite_store = True
    store.sqlite_store = FakeSQLiteStore()

    await store.close()

    assert calls == ["sqlite.close"]
