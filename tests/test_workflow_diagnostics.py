import logging

import httpx
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from novelvideo.api.workflow_reads import (
    WorkflowDiagnosticsRoute,
    workflow_read_executor,
)
from novelvideo.freezone.workflow_diagnostics import (
    current_request_id,
    workflow_execution,
)


def test_request_validation_and_nested_worker_failure_are_correlated_and_safe(caplog):
    app = FastAPI()
    routes = APIRouter(route_class=WorkflowDiagnosticsRoute)
    private = (
        "test-password value",
        "test-token",
        "first@example.org",
        "+1 212-555-0101",
    )

    @routes.get("/canvases/{canvas_id}/workflow-runs/{run_id}")
    async def runs(canvas_id: str, run_id: str, limit: int):
        def downstream():
            try:
                raise httpx.ReadTimeout(
                    "provider stalled "
                    + str(
                        dict(
                            password=private[0],
                            token=private[1],
                            email=private[2],
                            phone=private[3],
                        )
                    )
                )
            except httpx.ReadTimeout as exc:
                raise RuntimeError("delivery unavailable") from exc

        await workflow_read_executor().run("delivery", downstream)

    app.include_router(routes)
    client = TestClient(app)
    with caplog.at_level(logging.INFO):
        invalid = client.get("/canvases/c1/workflow-runs/r1?limit=invalid")
        failed = client.get("/canvases/c1/workflow-runs/r1?limit=1")
    assert invalid.status_code == 422 and failed.status_code == 500
    assert invalid.headers["x-request-id"] != failed.headers["x-request-id"]
    assert "error_kind=validation" in caplog.text
    worker = next(
        r.getMessage()
        for r in caplog.records
        if "stage=delivery " in r.getMessage() and "error_kind=" in r.getMessage()
    )
    for expected in (
        "error_kind=downstream_timeout",
        "ReadTimeout",
        "provider stalled",
        "RuntimeError",
        "delivery unavailable",
        "canvas_id=c1",
        "run_id=r1",
        failed.headers["x-request-id"],
        "downstream",
    ):
        assert expected in worker
    for secret in private:
        assert secret not in caplog.text


def test_worker_retries_keep_request_id_and_get_distinct_execution_ids():
    with workflow_execution() as request:
        origin = current_request_id()
    assert origin and current_request_id() is None
    with workflow_execution(request_id=origin, run_id="r1") as first:
        assert current_request_id() == origin
    with workflow_execution(request_id=origin, run_id="r1") as retry:
        assert current_request_id() == origin
    assert (
        len({request["execution_id"], first["execution_id"], retry["execution_id"]})
        == 3
    )


def test_history_scan_counts_physical_io_and_reports_rss(tmp_path, caplog):
    from novelvideo.freezone.history import (
        generation_history_dir,
        read_canvas_generation_history,
    )

    directory = generation_history_dir(tmp_path) / "c1"
    directory.mkdir(parents=True)
    data = b'{"id":"r1"}\n{"_deleted_record_id":"r1"}\n'
    (directory / "node.jsonl").write_bytes(data)
    with workflow_execution(canvas_id="c1") as trace, caplog.at_level(logging.INFO):
        assert (
            read_canvas_generation_history(project_dir=tmp_path, canvas_id="c1") == []
        )
    for field in (
        "scan_files=1",
        "scan_records=2",
        f"read_bytes={len(data) * 2}",
        "worker_peak_rss_bytes=",
        trace["request_id"],
    ):
        assert field in caplog.text


def test_internal_failure_has_safe_stack_location(caplog):
    from novelvideo.freezone.workflow_diagnostics import log_workflow_error

    try:
        raise RuntimeError("persist failed")
    except RuntimeError as exc:
        log_workflow_error("settlement", exc)
    assert "error_kind=internal" in caplog.text
    assert "test_internal_failure_has_safe_stack_location" in caplog.text


def test_authorization_and_private_accounting_diagnostics_are_scrubbed(caplog):
    from novelvideo.freezone.workflow_diagnostics import log_workflow_error

    log_workflow_error("delivery", RuntimeError("Authorization: Bearer abc-private"))
    log_workflow_error("accounting", RuntimeError("provider private body"), include_message=False)
    log_workflow_error(
        "delivery", RuntimeError("nested credential rejected: token=['first-private', 'other-private']")
    )
    log_workflow_error("delivery", RuntimeError("Authorization: Basic private-basic"))
    for secret in ("abc-private", "private-basic", "first-private", "other-private"):
        assert secret not in caplog.text
    assert "nested credential rejected" in caplog.text
    assert "provider private body" not in caplog.text
    assert "[private]" in caplog.text and "RuntimeError" in caplog.text


def test_compound_private_fields_are_redacted_in_nested_exception_causes(caplog):
    import json

    from novelvideo.freezone.workflow_diagnostics import log_workflow_error

    keys = (
        "user_password", "userPassword", "first_name", "lastName", "home_address",
        "homeAddress", "customer_phone_number", "profileEmailAddress", "refreshToken",
        "contact_first_name", "customerLastName", "billingAddressLine1",
    )
    for key in keys:
        caplog.clear()
        marker = "synthetic-sensitive-value"
        payload = {"metadata": {"contact": [{key: [{"value": marker}]}]}}
        try:
            try:
                raise ValueError("provider rejected " + json.dumps(payload))
            except ValueError as exc:
                raise RuntimeError("persist failed " + repr(payload)) from exc
        except RuntimeError as exc:
            log_workflow_error("settlement", exc)
        assert marker not in caplog.text, key
        for detail in ("RuntimeError", "persist failed", "ValueError", "provider rejected", "settlement"):
            assert detail in caplog.text
