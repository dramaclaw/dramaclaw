"""Freezone 视频节点辅助逻辑。

包含：
- 文生视频运镜模板库
- 角色素材库本地持久化
- 视频提示词组装
- 全能参考输入校验
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import portalocker

from novelvideo.ports.video_receipts import VideoReceiptRef
from novelvideo.shared.failure_signals import with_upstream_status
from novelvideo.freezone.paths import freezone_root
from novelvideo.video_backend import RETIRED_SEEDANCE_MODELS
from novelvideo.video_duration import (
    normalize_video_duration_for_backend as normalize_video_duration_for_backend,
    video_duration_bounds_for_backend,
)

VIDEO_CAMERA_TEMPLATES: list[dict[str, str]] = [
    {
        "id": "locked_off",
        "name": "固定镜头",
        "prompt": "镜头固定，机位稳定，不推不摇不移，由角色和环境自然完成表演。",
    },
    {
        "id": "follow_tracking",
        "name": "跟随拍摄",
        "prompt": "镜头持续跟随主体移动，保持主角始终处于视觉中心，运动自然顺滑。",
    },
    {
        "id": "orbit_up",
        "name": "盘旋抬升",
        "prompt": "镜头围绕主体盘旋，同时缓慢抬升，营造空间展开和情绪提升。",
    },
    {
        "id": "orbit_down",
        "name": "盘旋下降",
        "prompt": "镜头围绕主体盘旋，同时缓慢下降，营造压迫感和沉浸式包围。",
    },
    {
        "id": "tilt_up",
        "name": "镜头上摇",
        "prompt": "镜头从下往上平滑上摇，逐步揭示主体上方信息与空间高度。",
    },
    {
        "id": "tilt_down",
        "name": "镜头下摇",
        "prompt": "镜头从上往下平滑下摇，逐步聚焦主体动作与地面细节。",
    },
    {
        "id": "pan_left",
        "name": "镜头左摇",
        "prompt": "镜头向左平滑横摇，带出画面左侧环境与叙事信息。",
    },
    {
        "id": "pan_right",
        "name": "镜头右摇",
        "prompt": "镜头向右平滑横摇，带出画面右侧环境与叙事信息。",
    },
    {
        "id": "pedestal_up",
        "name": "镜头上升",
        "prompt": "镜头整体垂直上升，视角逐步抬高，增强空间层次和临场感。",
    },
    {
        "id": "pedestal_down",
        "name": "镜头下降",
        "prompt": "镜头整体垂直下降，视角逐步压低，强化人物压迫和沉浸感。",
    },
    {
        "id": "truck_left",
        "name": "镜头左移",
        "prompt": "镜头整体向左平移，保持运镜稳定，突出场景横向调度。",
    },
    {
        "id": "truck_right",
        "name": "镜头右移",
        "prompt": "镜头整体向右平移，保持运镜稳定，突出场景横向调度。",
    },
]

LEGACY_FREEZONE_VIDEO_BACKEND_ALIASES: dict[str, str] = {
    "huimeng_seedance20_fast": "newapi_seedance-2.0-fast",
    "huimeng_seedance-2.0-fast": "newapi_seedance-2.0-fast",
    "seedance_2": "newapi_seedance-2.0-fast",
    "huimeng_seedance10_fast": "newapi_seedance-1.0-pro-fast",
    "huimeng_seedance-1.0-pro-fast": "newapi_seedance-1.0-pro-fast",
    "seedance_fast": "newapi_seedance-1.0-pro-fast",
    "huimeng_seedance15_pro": "newapi_seedance-1.5-pro",
    "huimeng_seedance-1.5-pro": "newapi_seedance-1.5-pro",
    "seedance_pro": "newapi_seedance-1.5-pro",
    "seedance_pro_silent": "newapi_seedance-1.5-pro",
}

LEGACY_FREEZONE_VIDEO_LABEL_ALIASES: dict[str, str] = {
    "huimeng seedance 2.0 fast": "newapi_seedance-2.0-fast",
    "huimeng seedance 1.0 pro fast": "newapi_seedance-1.0-pro-fast",
    "huimeng seedance 1.5 pro": "newapi_seedance-1.5-pro",
    "seedance 1.0 fast": "newapi_seedance-1.0-pro-fast",
    "seedance 1.5 有声": "newapi_seedance-1.5-pro",
    "seedance 1.5 无声": "newapi_seedance-1.5-pro",
}

FREEZONE_DEFAULT_VIDEO_BACKEND = "newapi_seedance-2.0-fast"
FREEZONE_NEWAPI_VIDEO_BACKENDS = {
    "newapi_seedance-2.0",
    "newapi_seedance-2.0-fast",
    "newapi_seedance-2.0-value",
    "newapi_seedance-2.0-fast-value",
    "newapi_happyhorse-1.0",
}
FREEZONE_DISABLED_VIDEO_BACKENDS = {"newapi_grok-video-channel"}


def get_video_camera_templates() -> list[dict[str, str]]:
    return [dict(item) for item in VIDEO_CAMERA_TEMPLATES]


def get_video_camera_template(template_id: str | None) -> dict[str, str] | None:
    if not template_id:
        return None
    for item in VIDEO_CAMERA_TEMPLATES:
        if item["id"] == template_id:
            return dict(item)
    return None


def normalize_video_aspect_ratio(value: str | None) -> str:
    text = str(value or "").strip().lower()
    if text in {"auto", "adaptive"}:
        return "auto"
    if not text:
        return "16:9"
    return text


def supported_image_aspect_ratio(
    frame_path: str, options: list[str] | None
) -> str:
    """Choose the closest supported fixed ratio for the locked first frame.

    NewAPI canonicalizes adaptive to auto, which does not guarantee source
    geometry; a fixed catalog ratio survives the final wire contract.
    """
    size = _read_reference_image_size(Path(frame_path))
    if size is None:
        return "auto"
    supported: list[tuple[str, float]] = []
    for option in options or []:
        try:
            width, height = (float(part) for part in option.split(":"))
        except (ValueError, TypeError):
            continue
        if width > 0 and height > 0:
            supported.append((option, width / height))
    if not supported:
        return "auto"
    source_ratio = size[0] / size[1]
    return min(
        supported,
        key=lambda candidate: abs(math.log(source_ratio / candidate[1])),
    )[0]


def normalize_video_resolution(value: str | None) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return "720p"
    return text


FREEZONE_SEEDANCE2_RESOLUTION_OPTIONS_BY_MODEL: dict[str, tuple[str, ...]] = {
    "seedance-2.0-fast": ("480p", "720p"),
    "seedance-2.0": ("480p", "720p", "1080p"),
    "seedance-2.0-value": ("720p", "1080p"),
    "seedance-2.0-fast-value": ("720p", "1080p"),
}
FREEZONE_DEFAULT_VIDEO_RESOLUTION_OPTIONS = ("480p", "720p", "1080p")
FREEZONE_DEFAULT_SEEDANCE2_RESOLUTION_OPTIONS = ("480p", "720p")
FREEZONE_HAPPYHORSE_RESOLUTION_OPTIONS = ("720p", "1080p")
FREEZONE_GROK_VIDEO_CHANNEL_RESOLUTION_OPTIONS = ("720p", "480p")


def _freezone_video_model_from_backend(backend: str | None) -> str:
    text = str(backend or "").strip().lower()
    for prefix in ("newapi_", "huimeng_", "huimengi_"):
        if text.startswith(prefix):
            return text[len(prefix) :].strip()
    return text


def is_retired_video_node_model(model: str | None) -> bool:
    """Match the execution model, including IDs saved by older canvases."""
    token = str(model or "").strip().casefold()
    canonical = (
        LEGACY_FREEZONE_VIDEO_BACKEND_ALIASES.get(token)
        or LEGACY_FREEZONE_VIDEO_LABEL_ALIASES.get(token)
        or token
    )
    return _freezone_video_model_from_backend(canonical) in RETIRED_SEEDANCE_MODELS


def freezone_video_resolution_options(backend: str | None) -> tuple[str, ...]:
    model = _freezone_video_model_from_backend(backend)
    if model == "grok-video-channel":
        return FREEZONE_GROK_VIDEO_CHANNEL_RESOLUTION_OPTIONS
    if model == "happyhorse-1.0":
        return FREEZONE_HAPPYHORSE_RESOLUTION_OPTIONS
    if model.startswith("seedance-2.0"):
        return FREEZONE_SEEDANCE2_RESOLUTION_OPTIONS_BY_MODEL.get(
            model,
            FREEZONE_DEFAULT_SEEDANCE2_RESOLUTION_OPTIONS,
        )
    return FREEZONE_DEFAULT_VIDEO_RESOLUTION_OPTIONS


def is_freezone_seedance2_value_backend(backend: str | None) -> bool:
    model = _freezone_video_model_from_backend(backend)
    return model in {"seedance-2.0-value", "seedance-2.0-fast-value"}


def default_freezone_seedance2_scene_optimize(backend: str | None) -> str:
    model = _freezone_video_model_from_backend(backend)
    return "realistic" if model == "seedance-2.0-fast-value" else "anime"


def normalize_freezone_seedance2_scene_optimize(
    backend: str | None,
    value: str | None,
) -> str:
    if not is_freezone_seedance2_value_backend(backend):
        return ""
    text = str(value or "").strip().lower()
    if text in {"anime", "realistic"}:
        return text
    return default_freezone_seedance2_scene_optimize(backend)


def normalize_video_resolution_for_backend(
    backend: str | None,
    value: str | None,
    configured_options: list[str] | tuple[str, ...] | None = None,
) -> str:
    resolution = normalize_video_resolution(value)
    configured = tuple(
        str(option).strip()
        for option in (configured_options or ())
        if str(option).strip()
    )
    if configured:
        matched = next(
            (option for option in configured if option.lower() == resolution.lower()),
            None,
        )
        if matched is not None:
            return normalize_video_resolution(matched)
        preferred = next(
            (option for option in configured if option.lower() == "720p"),
            None,
        )
        return normalize_video_resolution(preferred or configured[0])
    options = freezone_video_resolution_options(backend)
    if resolution in options:
        return resolution
    if "720p" in options:
        return "720p"
    return options[0]


def freezone_video_duration_bounds(
    backend: str | None,
) -> tuple[int | None, int | None]:
    return video_duration_bounds_for_backend(backend)


def _freezone_newapi_video_options() -> dict[str, str]:
    from novelvideo.generators.video_generator import newapi_video_backend_options

    options = {
        key: value
        for key, value in newapi_video_backend_options().items()
        if key in FREEZONE_NEWAPI_VIDEO_BACKENDS
    }
    options.setdefault("newapi_happyhorse-1.0", "HappyHorse 1.0")
    if FREEZONE_DEFAULT_VIDEO_BACKEND not in options:
        return options
    ordered = {FREEZONE_DEFAULT_VIDEO_BACKEND: options[FREEZONE_DEFAULT_VIDEO_BACKEND]}
    ordered.update(
        (key, value)
        for key, value in options.items()
        if key != FREEZONE_DEFAULT_VIDEO_BACKEND
    )
    return ordered


def get_freezone_video_model_options() -> list[dict[str, Any]]:
    data: list[dict[str, Any]] = []
    for backend, label in _freezone_newapi_video_options().items():
        duration_bounds = freezone_video_duration_bounds(backend)
        item = {
            "id": backend,
            "providerId": "newapi",
            "provider": "newapi",
            "apiModel": backend,
            "api_model": backend,
            "label": label,
            "backend": backend,
            "resolutionOptions": list(freezone_video_resolution_options(backend)),
            "resolution_options": list(freezone_video_resolution_options(backend)),
            "minDuration": duration_bounds[0],
            "min_duration": duration_bounds[0],
            "maxDuration": duration_bounds[1],
            "max_duration": duration_bounds[1],
        }
        if is_freezone_seedance2_value_backend(backend):
            item.update(
                {
                    "sceneOptimizeOptions": ["anime", "realistic"],
                    "scene_optimize_options": ["anime", "realistic"],
                    "defaultSceneOptimize": default_freezone_seedance2_scene_optimize(
                        backend
                    ),
                    "default_scene_optimize": default_freezone_seedance2_scene_optimize(
                        backend
                    ),
                }
            )
        data.append(item)
    return data


def get_freezone_video_model_names() -> list[str]:
    return list(_freezone_newapi_video_options().keys())


def resolve_freezone_video_backend(model: str | None) -> str:
    text = str(model or "").strip()
    options = _freezone_newapi_video_options()
    if not text:
        return (
            FREEZONE_DEFAULT_VIDEO_BACKEND
            if FREEZONE_DEFAULT_VIDEO_BACKEND in options
            else next(iter(options))
        )
    if text in options:
        return text
    if text in FREEZONE_DISABLED_VIDEO_BACKENDS or is_retired_video_node_model(text):
        raise ValueError(f"unknown video model: {text}")

    folded = text.casefold()
    for backend, label in options.items():
        if label.casefold() == folded:
            return backend

    alias = LEGACY_FREEZONE_VIDEO_BACKEND_ALIASES.get(text)
    if alias:
        return alias
    label_alias = LEGACY_FREEZONE_VIDEO_LABEL_ALIASES.get(folded)
    if label_alias:
        return label_alias

    from novelvideo.generators.video_generator import parse_newapi_video_backend

    parsed = parse_newapi_video_backend(text)
    if parsed and not is_retired_video_node_model(parsed):
        return text
    raise ValueError(f"unknown video model: {text}")


def is_freezone_seedance2_backend(backend: str | None) -> bool:
    text = str(backend or "").strip()
    if text == "seedance_2":
        return True

    from novelvideo.generators.huimengi import parse_huimeng_video_backend
    from novelvideo.generators.video_generator import parse_newapi_video_backend

    model = parse_newapi_video_backend(text) or parse_huimeng_video_backend(text)
    return bool(model and model.startswith("seedance-2.0"))


def is_freezone_seedance_backend(backend: str | None) -> bool:
    """任何代际的 Seedance（1.0/1.5/2.x）——参考图尺寸规则只对它们成立。"""
    text = str(backend or "").strip()
    if text in {"seedance_2", "seedance_fast"}:
        return True

    from novelvideo.generators.huimengi import parse_huimeng_video_backend
    from novelvideo.generators.video_generator import parse_newapi_video_backend

    model = parse_newapi_video_backend(text) or parse_huimeng_video_backend(text)
    return bool(model and model.startswith("seedance"))


def is_freezone_happyhorse_backend(backend: str | None) -> bool:
    from novelvideo.generators.video_generator import parse_newapi_video_backend

    model = parse_newapi_video_backend(backend) or _freezone_video_model_from_backend(
        backend
    )
    return model == "happyhorse-1.0"


def _coarse_mark_region(mark: dict[str, Any]) -> str:
    px = mark.get("point_x")
    py = mark.get("point_y")
    if not isinstance(px, (int, float)) or not isinstance(py, (int, float)):
        box_x = mark.get("box_x")
        box_y = mark.get("box_y")
        box_width = mark.get("box_width")
        box_height = mark.get("box_height")
        if all(
            isinstance(value, (int, float))
            for value in [box_x, box_y, box_width, box_height]
        ):
            px = float(box_x) + float(box_width) / 2.0
            py = float(box_y) + float(box_height) / 2.0
    if isinstance(px, (int, float)) and isinstance(py, (int, float)):
        horizontal = "左侧" if px < 0.33 else "右侧" if px > 0.66 else "中部"
        vertical = "上方" if py < 0.33 else "下方" if py > 0.66 else "中间"
        return f"{horizontal}{vertical}"
    return ""


def format_video_marks(marks: list[dict[str, Any]] | None) -> str:
    clean_marks = [
        mark for mark in (marks or []) if str(mark.get("label") or "").strip()
    ]
    if not clean_marks:
        return ""

    lines: list[str] = []
    for mark in clean_marks:
        label = str(mark.get("label") or "").strip()
        region = _coarse_mark_region(mark)
        note = str(mark.get("note") or "").strip()
        suffix_parts = [part for part in [region, note] if part]
        suffix = f"（{'，'.join(suffix_parts)}）" if suffix_parts else ""
        lines.append(f"- {label}{suffix}")
    return "重点元素标记：\n" + "\n".join(lines)


def build_freezone_video_prompt(
    *,
    user_prompt: str,
    camera_template_id: str | None = None,
    character_names: list[str] | None = None,
    marks: list[dict[str, Any]] | None = None,
) -> str:
    parts = [str(user_prompt or "").strip()]

    template = get_video_camera_template(camera_template_id)
    if template:
        parts.append(f"运镜模板：{template['name']}。{template['prompt']}")

    if character_names:
        joined = "、".join(name for name in character_names if name)
        if joined:
            parts.append(
                f"角色一致性要求：保持 {joined} 的外观、服装和身份特征稳定一致。"
            )

    marks_block = format_video_marks(marks)
    if marks_block:
        parts.append(marks_block)

    parts.append(
        "输出要求：生成单条连贯视频镜头，动作自然，运动平滑，避免闪烁、变形、跳帧和主体身份漂移。"
    )
    return "\n".join(part for part in parts if part)


def build_freezone_image_to_video_prompt(
    *,
    user_prompt: str = "",
    camera_template_id: str | None = None,
    marks: list[dict[str, Any]] | None = None,
    reference_image_count: int = 1,
) -> str:
    parts: list[str] = []

    if user_prompt and user_prompt.strip():
        parts.append(user_prompt.strip())

    template = get_video_camera_template(camera_template_id)
    if template:
        parts.append(f"运镜模板：{template['name']}。{template['prompt']}")

    marks_block = format_video_marks(marks)
    if marks_block:
        parts.append(marks_block)

    # 0 张图时一句都不加：视频编辑复用的就是这个 builder（routes/freezone.py 的
    # video-edit 端点），一张参考图都没有时还写「把输入图片作为主体…」是在描述一个
    # 不存在的素材 —— 厂商靠提示词判定任务类型，这种无中生有的话只会干扰它。
    image_count = 1 if reference_image_count is None else int(reference_image_count)
    if image_count > 1:
        parts.append(
            "图片参考约束：综合参考多张输入图片，优先保持主体身份、外观、服装、场景线索与整体风格一致，"
            "不要把多张图拼贴成多画面。"
        )
    elif image_count == 1:
        parts.append(
            "图片参考约束：把输入图片作为主体、外观、色调、质感和整体风格参考，由提示词主导视频内容；"
            "不要强制把输入图片锁定为视频第一帧。"
        )
    parts.append(
        "输出要求：生成单条连贯视频镜头，动作自然，运动平滑，避免闪烁、变形、跳帧和主体身份漂移。"
    )
    return "\n".join(part for part in parts if part)


# 「视频延长」和画布「智能续写」共用同一句要求——两者对厂商来说是同一种任务。
VIDEO_EXTEND_REQUIREMENT = (
    "视频延长要求：从输入视频的结尾继续生成，保持主体身份、场景、光线、镜头运动、"
    "声音与叙事连续，不要重做或编辑输入视频已有内容。"
)


def build_freezone_video_extend_prompt(
    *,
    user_prompt: str,
    camera_template_id: str | None = None,
) -> str:
    """Build an explicit continuation prompt without reference/edit wording."""

    parts = [str(user_prompt or "").strip()]
    template = get_video_camera_template(camera_template_id)
    if template:
        parts.append(f"运镜模板：{template['name']}。{template['prompt']}")
    parts.append(VIDEO_EXTEND_REQUIREMENT)
    return "\n".join(part for part in parts if part)


def build_freezone_keyframe_video_prompt(
    *,
    user_prompt: str = "",
    camera_template_id: str | None = None,
    marks: list[dict[str, Any]] | None = None,
    has_first_frame: bool = True,
    has_last_frame: bool = True,
) -> str:
    parts: list[str] = []

    if user_prompt and user_prompt.strip():
        parts.append(user_prompt.strip())

    template = get_video_camera_template(camera_template_id)
    if template:
        parts.append(f"运镜模板：{template['name']}。{template['prompt']}")

    marks_block = format_video_marks(marks)
    if marks_block:
        parts.append(marks_block)

    if has_first_frame and has_last_frame:
        parts.append(
            "首尾帧约束：严格从首帧自然过渡到尾帧，保持主体身份、构图逻辑、光线与场景连续。"
        )
    elif has_first_frame:
        parts.append(
            "首帧约束：严格继承输入图片中的主体、构图、服装、光线和场景信息，把输入图作为视频首帧参考。"
        )
    elif has_last_frame:
        parts.append(
            "尾帧约束：以输入图片作为目标收束画面，确保镜头最终自然落到该主体状态和构图。"
        )

    parts.append(
        "输出要求：生成单条连贯视频镜头，动作自然，运动平滑，避免闪烁、变形、跳帧、主体身份漂移和首尾帧跳变。"
    )
    return "\n".join(part for part in parts if part)


def build_freezone_omni_video_prompt(
    *,
    user_prompt: str,
    theme: str = "",
    camera_template_id: str | None = None,
    marks: list[dict[str, Any]] | None = None,
    reference_items: list[dict[str, Any]] | None = None,
    continuation: bool = False,
) -> str:
    """continuation：画布「智能续写」。要求与「视频延长」一致，不带全能参考那套措辞
    （其中「这是视频参考生成新的视频」与续写正相反）。"""

    parts = [str(user_prompt or "").strip()]

    if theme and theme.strip():
        parts.append(f"主题要求：{theme.strip()}")

    template = get_video_camera_template(camera_template_id)
    if template:
        parts.append(f"运镜模板：{template['name']}。{template['prompt']}")

    marks_block = format_video_marks(marks)
    if marks_block:
        parts.append(marks_block)

    if continuation:
        parts.append(VIDEO_EXTEND_REQUIREMENT)
        return "\n".join(part for part in parts if part)

    parts.append(
        "全能参考模式要求：综合文本、图像、视频、音频、文件和网页链接参考进行统一建模，"
        "优先保持主体身份、场景连续性、风格一致性和动作自然性。"
    )
    counts = summarize_omni_reference_counts(reference_items or [])
    single_video_reference_instruction = "这是视频参考生成新的视频，不是视频编辑。"
    if (
        counts["video_count"] == 1
        and counts["image_count"] == 0
        and counts["audio_count"] == 0
        and counts["file_count"] == 0
        and counts["link_count"] == 0
        and single_video_reference_instruction not in "\n".join(parts)
    ):
        parts.append(single_video_reference_instruction)
    parts.append(
        "输出要求：生成单条连贯视频镜头，动作自然，运动平滑，避免闪烁、变形、跳帧和主体身份漂移。"
    )
    return "\n".join(part for part in parts if part)


def summarize_omni_reference_counts(items: list[dict[str, Any]]) -> dict[str, int]:
    image_count = sum(1 for item in items if str(item.get("type")) == "image")
    video_count = sum(1 for item in items if str(item.get("type")) == "video")
    audio_count = sum(1 for item in items if str(item.get("type")) == "audio")
    file_count = sum(1 for item in items if str(item.get("type")) == "file")
    link_count = sum(1 for item in items if str(item.get("type")) == "link")
    return {
        "image_count": image_count,
        "video_count": video_count,
        "audio_count": audio_count,
        "file_count": file_count,
        "link_count": link_count,
        "total_count": image_count + video_count + audio_count + file_count + link_count,
    }


def validate_omni_reference_limits(
    items: list[dict[str, Any]],
    *,
    image_max: int = 9,
    video_max: int = 3,
    audio_max: int = 3,
    file_max: int = 0,
    link_max: int = 0,
    total_max: int = 12,
) -> None:
    counts = summarize_omni_reference_counts(items)
    if counts["total_count"] > total_max:
        raise ValueError(f"references total count must be <= {total_max}")
    if counts["image_count"] > image_max:
        raise ValueError(f"image references count must be <= {image_max}")
    if counts["video_count"] > video_max:
        raise ValueError(f"video references count must be <= {video_max}")
    if counts["audio_count"] > audio_max:
        raise ValueError(f"audio references count must be <= {audio_max}")
    if counts["file_count"] > file_max:
        raise ValueError(f"file references count must be <= {file_max}")
    if counts["link_count"] > link_max:
        raise ValueError(f"link references count must be <= {link_max}")
    if counts["file_count"] and counts["link_count"]:
        raise ValueError("reference_file and reference_link are mutually exclusive")


# 火山 Seedance 对参考图的硬规则（从 400 报文里实测）：
#   `[InvalidParameter.HeightTooSmall] Height must be between 300px and 6000px.`
# 宽高比 0.4~2.5 与 seedance2_i2v/assets.py 里分镜路径用的同一组数字。
MIN_OMNI_REFERENCE_IMAGE_PX = 300
MAX_OMNI_REFERENCE_IMAGE_PX = 6000
MIN_OMNI_REFERENCE_IMAGE_ASPECT = 0.4
MAX_OMNI_REFERENCE_IMAGE_ASPECT = 2.5


def _read_reference_image_size(path: Path) -> tuple[int, int] | None:
    """只读文件头拿尺寸；读不出（文件不存在 / 不是图片）返回 None 交给厂商判。"""
    try:
        from PIL import ExifTags, Image

        with Image.open(path) as img:
            width, height = img.size
            # Reference upload applies EXIF transpose. Match the displayed dimensions
            # without decoding the full image just to select its aspect ratio.
            if img.getexif().get(ExifTags.Base.Orientation) in (5, 6, 7, 8):
                width, height = height, width
    except Exception:  # noqa: BLE001 - 任何读取失败都不该替厂商拦请求
        return None
    if width <= 0 or height <= 0:
        return None
    return int(width), int(height)


def validate_omni_reference_image_dimensions(
    paths: list[str | Path | None],
    *,
    min_px: int = MIN_OMNI_REFERENCE_IMAGE_PX,
    max_px: int = MAX_OMNI_REFERENCE_IMAGE_PX,
    min_aspect: float = MIN_OMNI_REFERENCE_IMAGE_ASPECT,
    max_aspect: float = MAX_OMNI_REFERENCE_IMAGE_ASPECT,
) -> None:
    """参考图尺寸兜底校验，入队前拦住厂商必拒的图，省掉一次预扣 + 上传 + 退款。

    与 `validate_omni_reference_audio_durations` 同一口径：读不出尺寸的条目**不参与判定**。
    先报边长越界，再报宽高比，两类同时出现时只报前者。
    """
    out_of_range: list[str] = []
    bad_aspect: list[str] = []
    for raw in paths:
        text = str(raw or "").strip()
        if not text:
            continue
        path = Path(text)
        size = _read_reference_image_size(path)
        if size is None:
            continue
        width, height = size
        label = path.name or text
        if not (min_px <= width <= max_px and min_px <= height <= max_px):
            out_of_range.append(f"{label} ({width}x{height})")
            continue
        aspect = width / height
        if not (min_aspect <= aspect <= max_aspect):
            bad_aspect.append(f"{label} ({width}x{height}, {aspect:.2f})")
    if out_of_range:
        raise ValueError(
            f"参考图尺寸不符合要求，宽度和高度需在 {min_px} 至 {max_px} 像素之间: "
            + ", ".join(out_of_range)
        )
    if bad_aspect:
        raise ValueError(
            f"参考图宽高比需在 {min_aspect:g} 至 {max_aspect:g} 之间: "
            + ", ".join(bad_aspect)
        )


def effective_video_human_review(
    requested: bool,
    *,
    gen_mode: str | None,
    reference_items: list[dict] | None,
    last_frame_path: str | None = None,
) -> bool:
    """Review applies to visual input materials, never text-to-video requests."""
    if not requested or gen_mode in {"textToVideo", "text_to_video"}:
        return False
    return bool(last_frame_path and last_frame_path.strip()) or any(
        str(item.get("type") or "image") in {"image", "video"}
        and bool(str(item.get("path") or "").strip())
        for item in (reference_items or [])
    )


def create_freezone_video_generator(
    *, poll_once, accepted_job_receipt: VideoReceiptRef | None, **settings
):
    from novelvideo.generators.video_generator import create_video_generator

    try:
        return create_video_generator(**settings)
    except (OSError, ValueError, RuntimeError) as exc:
        if not poll_once or accepted_job_receipt is None:
            raise
        from novelvideo.freezone.video_submission import VideoSubmissionUnknown

        raise VideoSubmissionUnknown(
            accepted_job_receipt.job_id, "poll_configuration_unavailable"
        ) from exc


async def run_trusted_freezone_video_gen(
    *,
    project_dir: Path,
    job_id: str,
    prompt: str,
    egress_context: object,
    task_type: str,
    episode: int,
    beat_num: int,
    scope: str,
    reference_items: list[dict[str, str]] | None = None,
    aspect_ratio: str = "16:9",
    resolution: str = "720p",
    duration_seconds: int = 5,
    generate_audio: bool = False,
    human_review: bool = False,
    scene_optimize: str | None = None,
    backend: str = "newapi_seedance-2.0-fast",
    last_frame_path: str | None = None,
    audio_setting: str | None = None,
    gen_mode: str | None = None,
    model_params: dict[str, Any] | None = None,
    request_schema: dict[str, Any] | None = None,
    accepted_job_receipt: VideoReceiptRef | None = None,
    allow_new_video_submission: bool = True,
    video_resume: dict | None = None,
    poll_once: bool = False,
) -> Path:
    """Run the Freezone video leaf without losing its verified egress context."""

    from novelvideo.freezone.jobs import outputs_dir
    from novelvideo.generators.video_generator import (
        ShotReference,
        VideoGenStatus,
    )

    output_path = outputs_dir(project_dir, "freezone_video_gen") / f"{job_id}.mp4"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    references = [
        ShotReference(
            str(item.get("type") or "image"),
            str(item.get("path") or ""),
            str(item.get("role") or ""),
        )
        for item in (reference_items or [])
        if str(item.get("path") or "").strip()
    ]
    generator = create_freezone_video_generator(
        poll_once=poll_once,
        accepted_job_receipt=accepted_job_receipt,
        backend=backend,
        resolution=resolution,
        generate_audio=generate_audio,
        model_params=model_params,
        request_schema=request_schema,
        egress_context=egress_context,
    )
    first_image = next((ref for ref in references if ref.type == "image"), None)
    generate_kwargs: dict[str, Any] = {
        "image_path": first_image.path if first_image is not None else None,
        "prompt": prompt,
        "output_path": str(output_path),
        "aspect_ratio": aspect_ratio,
        "duration": float(duration_seconds),
        "last_frame_path": last_frame_path,
        "references": references,
        "human_review": effective_video_human_review(
            human_review,
            gen_mode=gen_mode,
            reference_items=reference_items,
            last_frame_path=last_frame_path,
        ),
        "seedance2_config": (
            {"scene_optimize": scene_optimize} if scene_optimize else None
        ),
        "gen_mode": gen_mode,
        "egress_context": egress_context,
        "task_type": task_type,
        "episode": episode,
        "beat_num": beat_num,
        "scope": scope,
    }
    if (
        accepted_job_receipt is not None
        and egress_context.billing_principal.kind == "local"
    ):
        generate_kwargs.update(
            accepted_job_receipt=accepted_job_receipt,
            allow_new_video_submission=allow_new_video_submission,
            video_resume=video_resume,
        )
        if poll_once:
            generate_kwargs.update(max_polls=1, poll_interval=0, recovery_poll_once=True)
    if audio_setting:
        generate_kwargs["audio_setting"] = audio_setting
    result = await generator.generate(**generate_kwargs)
    if not result or result.status is not VideoGenStatus.DONE:
        error = result.error if result else "video generation failed"
        raise with_upstream_status(
            RuntimeError(f"freezone video generation failed: {error}"),
            result,
        )
    if not output_path.exists():
        raise RuntimeError("video generation returned success without output")
    return output_path


# 全能参考音频时长：厂商（doubao-seedance-2-0 / r2v）有**两条互相独立**的规则，
# 两条都以 400 打回，只卡其中一条就等于没卡：
#   1. 逐条：`[InvalidParameter.DurationTooShort] Duration must be between 1.8s and 15.2s`
#   2. 总和：`the parameter audio total duration (seconds) specified in the request must
#      be less than or equal to 15.2 for model doubao-seedance-2-0 in r2v`
#
# 第 2 条是 2026-08-06 从 3060 环境两次失败任务里实测抓到的
# （freezone_video_gen/01KZ5R8ZZZY9M8T9F01H159RP7，gen_mode=allReference）。在那之前
# 前后端都只按第 1 条判定，3 条各 6s 每条都合法、总计 18s 必被厂商拒——用户白等一轮。
# 别再把总时长这条当成「我们自己臆想的规则」删掉。
MIN_OMNI_REFERENCE_AUDIO_SECONDS = 1.8
MAX_OMNI_REFERENCE_AUDIO_SECONDS = 15.2
MAX_OMNI_REFERENCE_AUDIO_TOTAL_SECONDS = 15.2


def _format_seconds(value: float) -> str:
    """按毫秒精度展示，去掉无意义尾随 0：15.2 → `15.2`、6.0 → `6`、1.799 → `1.799`。

    不能 `round(x, 1)`：15.201 显示成「15.2」时，用户看到的正好是合法边界值却被告知
    越界，只会怀疑我们算错了。前端 `formatClipSeconds` 是同一口径。
    """
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _exceeds(value: float, limit: float) -> bool:
    """`value > limit`，但先归整到毫秒。

    浮点和会自己漂出去：6 + 6 + 3.2 == 15.200000000000001，裸比较会把一组正好顶格
    15.2s 的合法音频判成超限。
    """
    return round(value - limit, 3) > 0


def validate_omni_reference_audio_durations(
    durations: list[tuple[str, float | None]],
    *,
    min_seconds: float | None = MIN_OMNI_REFERENCE_AUDIO_SECONDS,
    max_seconds: float | None = MAX_OMNI_REFERENCE_AUDIO_SECONDS,
    total_min_seconds: float | None = None,
    total_max_seconds: float | None = MAX_OMNI_REFERENCE_AUDIO_TOTAL_SECONDS,
    media_label: str = "audio",
) -> None:
    """全能参考音频时长兜底校验，入参是 `(标签, 秒数)`，秒数 None = 探测不出。

    探测不出的条目**不参与判定**：ffprobe 缺失 / 文件读不了时，宁可放过去让厂商判，
    也不要凭空拦死一次正常提交。这让总和成为**下界**，但判定方向仍然安全——漏算只会
    让和更小，所以「算出来超了」必定真超，不存在因此产生的误拦。

    三个上限各自可以传 `None` = **这项不判定**。逐条边界（1.8~15.2s）是从 Seedance 2.0
    的报文里实测出来的，只对它成立；管理员在目录里配了总时长、但模型不是 2.0 时，调用方
    应当把 min/max 传 None ——拿 2.0 的数字去卡别家模型就是凭空 400。

    太短 → 单条太长 → 总和太长，逐类上报；同时越界时报一类比混在一起列更好读。
    """
    measured = [
        (label, float(seconds))
        for label, seconds in durations
        if isinstance(seconds, (int, float))
        and not isinstance(seconds, bool)
        and seconds > 0
    ]
    if not measured:
        return

    def _clips(items: list[tuple[str, float]]) -> str:
        return ", ".join(f"{label} ({_format_seconds(value)}s)" for label, value in items)

    too_short = (
        [item for item in measured if _exceeds(min_seconds, item[1])]
        if min_seconds is not None
        else []
    )
    if too_short:
        raise ValueError(
            f"{media_label} reference duration must be >= {_format_seconds(min_seconds)}s: "
            + _clips(too_short)
        )
    too_long = (
        [item for item in measured if _exceeds(item[1], max_seconds)]
        if max_seconds is not None
        else []
    )
    if too_long:
        raise ValueError(
            f"{media_label} reference duration must be <= {_format_seconds(max_seconds)}s: "
            + _clips(too_long)
        )
    total = sum(value for _, value in measured)
    # 总时长下限只有在每一条素材都成功探测时才可判定；漏测会让和偏小，不能据此误拦。
    if (
        total_min_seconds is not None
        and len(measured) == len(durations)
        and _exceeds(total_min_seconds, total)
    ):
        raise ValueError(
            f"{media_label} references total duration must be >= "
            f"{_format_seconds(total_min_seconds)}s, got {_format_seconds(total)}s: "
            + _clips(measured)
        )
    if total_max_seconds is not None and _exceeds(total, total_max_seconds):
        raise ValueError(
            f"{media_label} references total duration must be <= "
            f"{_format_seconds(total_max_seconds)}s, got {_format_seconds(total)}s: "
            + _clips(measured)
        )


def video_character_library_path(project_dir: Path) -> Path:
    return freezone_root(project_dir) / "video_character_library.json"


# 关键区只是两份小 JSON 的读改写，正常毫秒级；等这么久还拿不到说明持锁方卡死了。
_LIBRARY_LOCK_TIMEOUT_SECONDS = 30.0
_LIBRARY_LOCK_RETRY_INTERVAL_SECONDS = 0.02


@contextmanager
def _library_lock(project_dir: Path) -> Iterator[None]:
    """串行化资产库两份 JSON（条目 + 文件夹）的「读→改→写」。

    API 多 worker 进程下，并发登记各自读到同一份旧列表、再整份写回，后写的会把
    先写的冲掉——一次上传 4 张只剩 2 张。条目和文件夹共用一把锁，因为删文件夹
    要同时改两份文件。锁不可重入：持锁期间不要再调用本模块其它加锁的函数。

    用 portalocker 而不是 fcntl：Windows 没有 fcntl，取不到锁就必须报错，绝不能
    静默放行。非阻塞 + 重试是因为 Windows 的阻塞锁自带固定超时，行为和 POSIX 不一致。
    """
    lock_path = freezone_root(project_dir) / "video_character_library.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + _LIBRARY_LOCK_TIMEOUT_SECONDS
    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        while True:
            try:
                portalocker.lock(lock_file, portalocker.LOCK_EX | portalocker.LOCK_NB)
                break
            except portalocker.exceptions.AlreadyLocked as exc:
                # 仅竞争重试；其余锁故障（如不支持锁的挂载）立即上抛。
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"asset library lock busy: {lock_path}"
                    ) from exc
                time.sleep(_LIBRARY_LOCK_RETRY_INTERVAL_SECONDS)
        try:
            yield
        finally:
            portalocker.unlock(lock_file)


def _write_json_atomic(path: Path, data: Any) -> None:
    """先写临时文件再 os.replace，读方永远看不到写了一半的 JSON。

    load_* 遇到解析失败会返回空列表，半截文件一旦被读到再写回，整个库就清空了。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix=f"{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, path)
    except BaseException:
        Path(temp_path).unlink(missing_ok=True)
        raise


def load_video_character_library(project_dir: Path) -> list[dict[str, Any]]:
    path = video_character_library_path(project_dir)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def save_video_character_library(
    project_dir: Path, items: list[dict[str, Any]]
) -> None:
    _write_json_atomic(video_character_library_path(project_dir), items)


LIBRARY_CATEGORIES = ("other", "character", "scene", "prop", "style", "audio")

# 资产库目录树。文件夹（保存位置）和类目（标签）是两个独立维度：类目只管
# 「这素材是干嘛的」，文件夹管「它放在哪」。系统文件夹两个——主线同步来的一律
# 收进 mainline；本地上传缺省落在 other（前端显示为「待分类资产」）。类目 key
# 同时充当同名系统文件夹的 key，这样老条目（没有 folder 字段）按类目归位即可，
# 不需要数据迁移。用户新建的文件夹用随机 id，不会和这些保留 key 撞上。
MAINLINE_FOLDER_KEY = "mainline"
RESERVED_FOLDER_KEYS = (MAINLINE_FOLDER_KEY, *LIBRARY_CATEGORIES)
# 与前端 assetLibraryItems.ts 的系统文件夹名保持一致，防止用户建出同名文件夹。
RESERVED_FOLDER_NAMES = ("主线", "待分类资产", "其它", "人物", "场景", "物品", "风格", "音效")
FOLDER_NAME_MAX_LEN = 20


def video_character_folders_path(project_dir: Path) -> Path:
    return freezone_root(project_dir) / "video_character_folders.json"


def load_video_character_folders(project_dir: Path) -> list[dict[str, Any]]:
    """读用户自建的资产库文件夹（系统文件夹不落盘，由前端按保留 key 生成）。"""
    path = video_character_folders_path(project_dir)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and item.get("id")]


def save_video_character_folders(project_dir: Path, folders: list[dict[str, Any]]) -> None:
    _write_json_atomic(video_character_folders_path(project_dir), folders)


def add_video_character_folder(project_dir: Path, *, name: str) -> dict[str, Any]:
    """新建一个资产库文件夹。重名（含系统文件夹名）直接拒绝，避免目录里两个同名项。"""
    clean = name.strip()
    with _library_lock(project_dir):
        folders = load_video_character_folders(project_dir)
        _validate_folder_name(clean, folders)
        folder = {
            "id": uuid.uuid4().hex[:12],
            "name": clean,
            "created_at": datetime.now().isoformat(),
        }
        folders.append(folder)
        save_video_character_folders(project_dir, folders)
    return folder


def _validate_folder_name(clean: str, folders: list[dict[str, Any]], *, skip_id: str = "") -> None:
    """新建/重命名共用的一套校验：非空、不超长、不撞系统名、不与其它文件夹重名。"""
    if not clean:
        raise ValueError("folder name is required")
    if len(clean) > FOLDER_NAME_MAX_LEN:
        raise ValueError(f"folder name must be <= {FOLDER_NAME_MAX_LEN} characters")
    if clean in RESERVED_FOLDER_NAMES:
        raise ValueError(f"folder name is reserved: {clean}")
    for folder in folders:
        if skip_id and str(folder.get("id")) == skip_id:
            continue
        if str(folder.get("name") or "").strip() == clean:
            raise ValueError(f"folder already exists: {clean}")


def update_video_character_folder(
    project_dir: Path,
    folder_id: str,
    *,
    name: str | None = None,
    cover: str | None = None,
) -> dict[str, Any] | None:
    """改名 / 换封面。只动传进来的字段，两者都不传视作空操作。

    封面存的是素材本身的 URL（前端从文件夹里挑一张），所以不需要额外的文件管理；
    素材被删掉后封面会指向失效 URL，前端按缺省封面渲染即可。
    """
    with _library_lock(project_dir):
        folders = load_video_character_folders(project_dir)
        target = next((f for f in folders if str(f.get("id")) == folder_id), None)
        if target is None:
            return None
        if name is not None:
            clean = name.strip()
            _validate_folder_name(clean, folders, skip_id=folder_id)
            target["name"] = clean
        if cover is not None:
            target["cover"] = cover.strip() or None
        save_video_character_folders(project_dir, folders)
    return target


def delete_video_character_folder(project_dir: Path, folder_id: str) -> int | None:
    """整柜清空：删掉文件夹本身，连同落在里面的素材条目。

    返回被删掉的素材条数；文件夹不存在时返回 ``None``。系统文件夹（主线/类目同名
    目录）不落盘，也就永远走不到这里——路由层按 id 找不到直接 404。
    """
    with _library_lock(project_dir):
        folders = load_video_character_folders(project_dir)
        kept_folders = [f for f in folders if str(f.get("id")) != folder_id]
        if len(kept_folders) == len(folders):
            return None
        items = load_video_character_library(project_dir)
        kept_items = [item for item in items if str(item.get("folder") or "") != folder_id]
        removed = len(items) - len(kept_items)
        if removed:
            save_video_character_library(project_dir, kept_items)
        save_video_character_folders(project_dir, kept_folders)
    return removed


def library_folder_keys(project_dir: Path) -> set[str]:
    """当前可用作「保存位置」的文件夹 key：系统保留 key + 用户自建文件夹 id。"""
    keys = set(RESERVED_FOLDER_KEYS)
    for folder in load_video_character_folders(project_dir):
        keys.add(str(folder.get("id")))
    return keys


def _resolve_library_folder(
    folder: str | None,
    *,
    existing: dict[str, Any] | None,
    source: str,
    category: str,
) -> str:
    """定出条目落在哪个文件夹，与前端 assetLibraryItems.ts 的归位逻辑保持一致。

    显式指定优先；其次沿用条目已有的位置（重复同步/重复登记不能把用户挪好的
    位置冲掉）；最后兜底——主线同步来的进 mainline，本地上传按类目进同名系统
    文件夹（没归类的就是 other，即「待分类资产」）。
    """
    if folder:
        return str(folder)
    if existing is not None:
        kept = existing.get("folder")
        if kept:
            return str(kept)
    if source != "upload":
        return MAINLINE_FOLDER_KEY
    return category


def _resolve_library_category(
    category: str | None,
    *,
    existing: dict[str, Any] | None,
    source: str,
    media: str,
) -> str:
    """定出条目的用途类目，与前端 assetLibraryItems.ts 的 deriveCategory 保持一致。

    优先用显式传入的类目；其次沿用条目已有的类目（主线重复同步不能把用户归好的
    类冲掉）；最后按来源/媒介兜底——人物/场景/道具对号入座，音频归音效，其余归其它。
    """
    if category in LIBRARY_CATEGORIES:
        return str(category)
    if existing is not None:
        kept = existing.get("category")
        if kept in LIBRARY_CATEGORIES:
            return str(kept)
    if source in ("character", "scene", "prop"):
        return source
    return "audio" if media == "audio" else "other"


def _upsert_library_item(
    items: list[dict[str, Any]],
    *,
    name: str,
    image_urls: list[str] | None,
    media: str,
    source: str,
    video_url: str | None,
    audio_url: str | None,
    item_id: str | None,
    category: str | None = None,
    folder: str | None = None,
    voice_design: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """纯内存 upsert：按 id 就地更新或追加 ``items``，返回写入的条目。

    不做任何磁盘 IO，供单条登记与批量同步复用（后者一次读、一次写即可）。
    """
    now = datetime.now().isoformat()
    urls = list(image_urls or [])
    if media == "video":
        cover = video_url
    elif media == "audio":
        cover = None
    else:
        cover = urls[0] if urls else None
    resolved_id = item_id or uuid.uuid4().hex[:12]
    existing_idx = next(
        (i for i, it in enumerate(items) if it.get("id") == resolved_id), None
    )
    existing = items[existing_idx] if existing_idx is not None else None
    resolved_category = _resolve_library_category(
        category, existing=existing, source=source, media=media
    )
    item = {
        "id": resolved_id,
        "name": name.strip(),
        "media": media,
        "source": source,
        "category": resolved_category,
        "folder": _resolve_library_folder(
            folder, existing=existing, source=source, category=resolved_category
        ),
        "image_urls": urls,
        "video_url": video_url,
        "audio_url": audio_url,
        "cover_url": cover,
        "created_at": existing.get("created_at") if existing else now,
        "updated_at": now,
    }
    if voice_design is not None:
        item["voice_design"] = voice_design
    elif existing and "voice_design" in existing:
        item["voice_design"] = existing["voice_design"]
    if existing_idx is not None:
        items[existing_idx] = item
    else:
        items.append(item)
    return item


def add_video_character_library_item(
    project_dir: Path,
    *,
    name: str,
    image_urls: list[str] | None = None,
    media: str = "image",
    source: str = "upload",
    video_url: str | None = None,
    audio_url: str | None = None,
    item_id: str | None = None,
    category: str | None = None,
    folder: str | None = None,
    voice_design: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把一条素材登记到资产库。

    图片走 ``image_urls``，视频/音频走 ``video_url`` / ``audio_url``。``item_id``
    非空时按 id upsert（主线同步用稳定合成 id，重复同步是更新而非新增）。
    ``category`` 是用途类目（标签），``folder`` 是保存位置，两者互不影响，缺省时
    分别按来源/媒介、按类目兜底推导。
    """
    with _library_lock(project_dir):
        items = load_video_character_library(project_dir)
        item = _upsert_library_item(
            items,
            name=name,
            image_urls=image_urls,
            media=media,
            source=source,
            video_url=video_url,
            audio_url=audio_url,
            item_id=item_id,
            category=category,
            folder=folder,
            voice_design=voice_design,
        )
        save_video_character_library(project_dir, items)
    return item


# 资产名只用于展示，给个宽松上限防止有人贴一整段文案进来把列表撑爆。
LIBRARY_ITEM_NAME_MAX_LEN = 60


def rename_video_character_library_item(
    project_dir: Path, item_id: str, *, name: str
) -> dict[str, Any] | None:
    """给资产库条目改名。条目不存在返回 ``None``，名字非法抛 ``ValueError``。

    只动 ``name`` 和 ``updated_at``：URL / 类目 / 保存位置一概不碰，画布上已经引用
    该素材的节点不受影响。和文件夹改名不同，素材名不要求唯一——同名素材在库里是
    常态（同一角色的多张参考图）。
    """
    clean = name.strip()
    if not clean:
        raise ValueError("item name is required")
    if len(clean) > LIBRARY_ITEM_NAME_MAX_LEN:
        raise ValueError(f"item name must be <= {LIBRARY_ITEM_NAME_MAX_LEN} characters")
    with _library_lock(project_dir):
        items = load_video_character_library(project_dir)
        target = next((item for item in items if str(item.get("id")) == item_id), None)
        if target is None:
            return None
        target["name"] = clean
        target["updated_at"] = datetime.now().isoformat()
        save_video_character_library(project_dir, items)
    return target


def delete_video_character_library_item(project_dir: Path, item_id: str) -> bool:
    with _library_lock(project_dir):
        items = load_video_character_library(project_dir)
        kept = [item for item in items if item.get("id") != item_id]
        if len(kept) == len(items):
            return False
        save_video_character_library(project_dir, kept)
    return True


def sync_mainline_assets_into_library(
    project_dir: Path,
    *,
    assets: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """把主线资产（已解析好 name/url/media/source/id）幂等写进资产库。

    ``assets`` 每项形如 ``{"id","name","media","source","url"}``。用稳定合成 id
    upsert，因此重复同步只更新 URL、不产生重复条目。返回同步后的完整库。

    整个批次只读一次、写一次库文件（内存里逐条 upsert），避免 N 条资产触发
    N 次全量 load+save 的 O(N²) IO。
    """
    with _library_lock(project_dir):
        items = load_video_character_library(project_dir)
        changed = False
        for asset in assets:
            media = str(asset.get("media") or "image")
            url = asset.get("url") or ""
            if not url:
                continue
            _upsert_library_item(
                items,
                name=str(asset.get("name") or ""),
                media=media,
                source=str(asset.get("source") or "upload"),
                item_id=str(asset.get("id") or "") or None,
                category=str(asset.get("category") or "") or None,
                image_urls=[url] if media == "image" else None,
                video_url=url if media == "video" else None,
                audio_url=url if media == "audio" else None,
            )
            changed = True
        if changed:
            save_video_character_library(project_dir, items)
    return items
