import pytest

from novelvideo.structured_ingest import ingest_source_text_structured


@pytest.mark.parametrize("source", ["第一集\n孙悟空走进寝房。", "第一集\n孙悟空快步走到门外\n他发现师父已经离开。"])
async def test_headerless_drama_is_rejected_before_source_is_replaced(tmp_path, source):
    from novelvideo.sqlite_store import SQLiteStore

    project = tmp_path / "project"
    store = SQLiteStore("demo", output_dir=str(project), state_dir=str(project))
    store.save_novel_content("已经导入的原文")
    uploaded = tmp_path / "upload.txt"
    uploaded.write_text(source)
    try:
        with pytest.raises(ValueError, match="精品剧必须包含场景头"):
            await ingest_source_text_structured(store, str(uploaded), spine_template="drama")
        assert store.load_novel_content() == "已经导入的原文"
    finally:
        await store.close()
