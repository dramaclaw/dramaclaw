import pytest


def test_cli_import_creates_structured_project_and_rejects_old_project(monkeypatch, tmp_path):
    from novelvideo import cli, config, structured_builders
    from novelvideo.knowledge_pipeline import LegacyProjectReimportRequired, is_structured_pipeline

    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path))
    source = tmp_path / "input.txt"
    source.write_text("第一章 归来\n林昭走进钟楼。")
    async def characters(store):
        return []
    monkeypatch.setattr(structured_builders, "build_characters_structured", characters)
    cli.import_novel(novel=str(source), project="new")
    assert is_structured_pipeline(tmp_path / "new")
    assert (tmp_path / "new/novel.txt").is_file()
    old = tmp_path / "old"
    old.mkdir()
    with pytest.raises(LegacyProjectReimportRequired):
        cli.import_novel(novel=str(source), project="old")
    assert not list(old.iterdir())
