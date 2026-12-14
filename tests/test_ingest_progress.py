"""Fast graph ingest progress reporting contracts."""

from pathlib import Path

import pytest

from novelvideo.project_context import ProjectContext

pytestmark = pytest.mark.m07


def test_ingest_store_progress_milestones_are_strictly_increasing() -> None:
    from novelvideo.structured_ingest import _PROGRESS

    milestones = list(_PROGRESS.values())
    assert milestones == sorted(set(milestones))
    assert milestones[0] > 0
    assert milestones[-1] == 1.0


def _ctx(tmp_path: Path) -> ProjectContext:
    return ProjectContext(
        project_id="proj_ingest",
        project_name="demo",
        owner_type="user",
        owner_id="owner",
        owner_username="alice",
        requester_user_id="editor",
        requester_username="bob",
        requester_principals=(("user", "editor"),),
        effective_role="editor",
        home_node_id="node_a",
        output_dir=tmp_path / "output",
        state_dir=tmp_path / "state",
        runtime_dir=tmp_path / "runtime",
        is_home_node=True,
    )


class _RecordingTaskManager:
    def __init__(self) -> None:
        self.updates: list[dict] = []

    def update_progress_for_project(self, ctx, task_type, episode, **kwargs):
        self.updates.append({"task_type": task_type, "episode": episode, **kwargs})


async def test_ingest_logs_preserve_intermediate_progress(tmp_path, monkeypatch):
    from novelvideo.project_config import save_project_config_in_state_dir
    from novelvideo.task_backend.runners import ingest

    ctx = _ctx(tmp_path)
    save_project_config_in_state_dir(ctx.state_dir, knowledge_pipeline="structured_v1")
    source = tmp_path / "source.txt"
    source.write_text("第一章 归来\n他回到了故乡。")
    manager = _RecordingTaskManager()
    monkeypatch.setattr(ingest, "get_task_manager", lambda: manager)
    result = await ingest._run_ingest_fast({"payload": {"novel_path": str(source)}}, ctx)
    assert result["status"] == "source_ready"
    progress = [update["progress"] for update in manager.updates]
    assert None in progress
    values = [value for value in progress if value is not None]
    assert values == sorted(values)
    assert values[-1] == 1.0
