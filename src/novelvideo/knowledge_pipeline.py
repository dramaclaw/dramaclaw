"""Select the knowledge format recorded in the raw project configuration."""

from __future__ import annotations

from pathlib import Path

KNOWLEDGE_PIPELINE_KEY = "knowledge_pipeline"

COGNEE_LEGACY = "cognee_legacy"
KNOWLEDGE_PIPELINE_STRUCTURED = "structured_v1"


class KnowledgePipelineUnsupported(RuntimeError):
    """Raised when a project asks for a capability its track does not provide.

    Structured projects must fail loudly here rather than fall back to the
    Cognee path: a silent fallback would re-bind the project to an embedding
    model, which is exactly what the second track exists to avoid.
    """

    error_code = "KNOWLEDGE_PIPELINE_UNSUPPORTED"


def knowledge_pipeline_from_state_dir(state_dir: str | Path | None) -> str:
    """Return the track recorded for a project, defaulting to the legacy one."""
    if not state_dir:
        return COGNEE_LEGACY

    from novelvideo.project_config import load_project_config_file_from_state_dir

    raw = load_project_config_file_from_state_dir(state_dir)
    value = str(raw.get(KNOWLEDGE_PIPELINE_KEY, "") or "").strip()
    return KNOWLEDGE_PIPELINE_STRUCTURED if value == KNOWLEDGE_PIPELINE_STRUCTURED else COGNEE_LEGACY


def is_structured_pipeline(state_dir: str | Path | None) -> bool:
    return knowledge_pipeline_from_state_dir(state_dir) == KNOWLEDGE_PIPELINE_STRUCTURED


def is_cognee_legacy(state_dir: str | Path | None) -> bool:
    return not is_structured_pipeline(state_dir)


class LegacyProjectReimportRequired(KnowledgePipelineUnsupported):
    error_code = "LEGACY_PROJECT_REIMPORT_REQUIRED"

    def __init__(self):
        super().__init__("该项目使用已退役的知识图谱。请新建项目并重新导入原文。")

    def response(self):
        return {"ok": False, "code": self.error_code, "error": str(self)}


def require_structured_pipeline(state_dir: str | Path) -> None:
    if not is_structured_pipeline(state_dir):
        raise LegacyProjectReimportRequired()
