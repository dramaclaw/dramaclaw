"""Address a receipt in the default store for file-based assertions."""

from pathlib import Path
from types import SimpleNamespace

from novelvideo.ports.video_receipts import VideoReceiptRef


def receipt_ref(tmp_path: Path, job_id: str) -> VideoReceiptRef:
    project = SimpleNamespace(project_id="project", state_dir=tmp_path / "state")
    return VideoReceiptRef(project, job_id)


def receipt_file(ref: VideoReceiptRef) -> Path:
    return (
        ref.project.state_dir
        / "freezone"
        / "accepted_video_jobs"
        / f"{ref.job_id}.json"
    )
