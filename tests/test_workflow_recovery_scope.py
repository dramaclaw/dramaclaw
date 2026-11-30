"""Bound recovery candidates, retained evidence and per-run timing."""
import asyncio
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

from novelvideo.freezone import workflow_recovery as recovery, workflow_runs as store


def _run(root):
    return store.create_workflow_run(
        project_dir=root, project_id="project", canvas_id="default", actor_id="owner",
        actions=[{"node_id": "image", "action": "generate_image"}],
    )["run_id"]


def test_scoped_links_and_history_keep_only_selected_run_and_compact_proof(tmp_path, monkeypatch):
    from novelvideo.freezone import history

    selected, other = _run(tmp_path), _run(tmp_path)
    with sqlite3.connect(tmp_path / "data.db") as db:
        db.executemany(
            "UPDATE workflow_run_actions SET task_key=? WHERE run_id=?",
            [("selected", selected), ("other", other)],
        )
    heavy = "x" * 1024 * 1024
    rows = [
        {"node_id": "image", "task_key": key, "prompt": heavy,
         "result": {"noise": heavy, "image_url": "data:image/png;base64," + heavy}}
        for key in ("selected", "other")
    ]
    monkeypatch.setattr(history, "iter_canvas_history_records", lambda *a, **kw: iter(rows))
    ctx = SimpleNamespace(state_dir=tmp_path, output_dir=tmp_path)
    keys, receipts, late = recovery.recovery_history(
        ctx, canvas_id="default", run_id=selected, manager=None
    )
    assert keys == {"selected"} and not late
    assert list(receipts) == [("selected", "image")]
    proof = receipts["selected", "image"]
    assert len(repr(proof)) < 500
    assert store._validate_action_artifact(
        action="generate_image", task_result=None, history_record=proof, project_dir=tmp_path
    ) == ("valid", None)
    assert [r["run_id"] for r in store.list_workflow_runs(
        project_dir=tmp_path, canvas_id="default", run_id=selected
    )] == [selected]


def test_slow_first_run_does_not_hide_second_run_overdue_age(tmp_path, monkeypatch, caplog):
    from novelvideo.api.routes import freezone

    run_ids = sorted([_run(tmp_path), _run(tmp_path)])
    start = 2_000_000_000
    instant = datetime.fromtimestamp(start, tz=timezone.utc).isoformat()
    with sqlite3.connect(tmp_path / "data.db") as db:
        db.execute("UPDATE workflow_runs SET status='running', lease_expires_at=?", (instant,))
    ctx = SimpleNamespace(project_id="project", state_dir=tmp_path, is_home_node=True)
    record = SimpleNamespace(
        id="project", state_dir=tmp_path, status="active", purged_at=None,
        owner_type="user", owner_id="owner",
    )
    elapsed = [0]
    maintained = []

    async def resolve(**kwargs):
        return ctx

    async def maintain(ctx, canvas_id, *, run_id):
        maintained.append(run_id)
        if run_id == run_ids[0]:
            elapsed[0] += 601
        with sqlite3.connect(tmp_path / "data.db") as db:
            db.execute("UPDATE workflow_runs SET status='completed' WHERE run_id=?", (run_id,))

    monkeypatch.setattr(recovery, "time", SimpleNamespace(monotonic=lambda: elapsed[0]))
    monkeypatch.setattr(recovery, "is_record_home_node", lambda record: True)
    monkeypatch.setattr(recovery, "resolve_project_context", resolve)
    monkeypatch.setattr(freezone, "maintain_server_workflow_canvas", maintain)
    with caplog.at_level("INFO"):
        asyncio.run(recovery.recover_project(record, now=start))
    assert maintained == run_ids
    second = [r.getMessage() for r in caplog.records if "run_id=" + run_ids[1] in r.getMessage()]
    assert any("stage=overdue age_seconds=601" in line for line in second)
    assert any("stage=recovered duration_seconds=601" in line for line in second)


def test_manual_hold_survives_retention_and_is_omitted_from_due_queue(tmp_path):
    held = _run(tmp_path)
    ordinary = _run(tmp_path)
    with sqlite3.connect(tmp_path / "data.db") as db:
        db.execute("UPDATE workflow_runs SET status='completed', completed_at='2000-01-01'")
        db.execute(
            "INSERT INTO workflow_recovery_manual_review VALUES(?,?,?,?,?,?)",
            (held, "project", "default", "", "missing_actor", 1),
        )
    assert [row["run_id"] for row in recovery._due_runs(tmp_path, now=1)] == [ordinary]
    assert store.prune_workflow_runs(project_dir=tmp_path, canvas_id="default") == [ordinary]
    assert store.read_workflow_run(project_dir=tmp_path, canvas_id="default", run_id=held)


def test_valid_task_text_short_circuits_unusable_history_path(tmp_path, monkeypatch):
    from pathlib import Path

    def unexpected_stat(*args, **kwargs):
        raise AssertionError("text evidence should short-circuit filesystem access")

    result = {"path": "x" * 5000, "text": "finished"}
    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", unexpected_stat)
        assert store._validate_action_artifact(
            action="generate_text", task_result=result, history_record={"result": {"path": "y" * 5000}},
            project_dir=tmp_path,
        ) == ("valid", None)


def test_media_validates_other_candidates_after_an_invalid_path(tmp_path):
    bad_path = "x" * 5000
    for good in ("/static/images/result.png", "artifact.png"):
        (tmp_path / "artifact.png").write_bytes(b"image")
        assert store._validate_action_artifact(
            action="generate_image", task_result={"path": bad_path},
            history_record={"result": {"images": [{"path": bad_path}, {"path": good}]}},
            project_dir=tmp_path,
        ) == ("valid", None)
    proof = store.history_artifact_proof({"path": bad_path}, tmp_path)
    assert proof.media_status != "valid" and len(repr(proof)) < 1000
