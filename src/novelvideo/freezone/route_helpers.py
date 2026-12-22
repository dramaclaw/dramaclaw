"""Freezone 路由辅助函数。

把 `src/novelvideo/api/routes/freezone.py` 里的纯辅助逻辑抽离出来，
让路由文件更聚焦于接口本身。
"""

from __future__ import annotations

import logging
import os
import uuid
from pathlib import Path
from typing import Optional

from fastapi import HTTPException

from novelvideo.api.schemas import (
    FreezoneCharacterMultiViewRequest,
    FreezoneImageCameraConfig,
    FreezoneImageStyleConfig,
    FreezoneImageTemplateMode,
    FreezoneRelightRequest,
    FreezoneTemplateEditRequest,
)
from novelvideo.config import IMAGE_GENERATION_SELECTIONS
from novelvideo.freezone.paths import resolve_static_url_to_path, safe_upload_filename, uploads_dir
from novelvideo.freezone.style_templates import (
    get_style_manifest_version,
    load_style_templates,
)
from novelvideo.freezone.video_node import load_video_character_library
from novelvideo.task_identity import task_state_key

logger = logging.getLogger(__name__)

FREEZONE_DEFAULT_IMAGE_SELECTION = "newapi_gpt_image2"
FREEZONE_DEFAULT_IMAGE_MODEL = FREEZONE_DEFAULT_IMAGE_SELECTION
SUPPORTED_FREEZONE_IMAGE_PROVIDERS = {"huimeng", "newapi", "openrouter", "openai"}
FREEZONE_IMAGE_CAMERA_OPTIONS = {
    "camera_bodies": [
        {"id": "panavision_dxl2", "label": "Panavision DXL2"},
        {"id": "arri_alexa_65", "label": "ARRI ALEXA 65"},
        {"id": "red_vraptor_xl", "label": "RED V-Raptor XL"},
        {"id": "sony_venice_2", "label": "Sony Venice 2"},
    ],
    "lenses": [
        {"id": "arri_signature_prime", "label": "Arri Signature Prime"},
        {"id": "cooke_s4i", "label": "Cooke S4/i"},
        {"id": "zeiss_supreme_prime", "label": "Zeiss Supreme Prime"},
        {"id": "panavision_primo_70", "label": "Panavision Primo 70"},
    ],
    "focal_lengths_mm": [8, 14, 24, 35, 50, 75, 125],
    "apertures": ["f/1.4", "f/2", "f/2.8", "f/4", "f/5.6", "f/8"],
}


def resolve_freezone_image_provider(provider: Optional[str], *, strict: bool = True) -> str:
    """把 Freezone 图片 provider 归一化到当前支持的 SuperTale 范围内。"""
    if provider and provider.strip():
        normalized = provider.strip().lower()
        if normalized not in SUPPORTED_FREEZONE_IMAGE_PROVIDERS:
            if not strict:
                return "newapi"
            raise HTTPException(
                400,
                "unsupported freezone image provider: "
                f"{provider}; expected one of {sorted(SUPPORTED_FREEZONE_IMAGE_PROVIDERS)}",
            )
        return normalized

    return "newapi"


def new_freezone_job_id() -> str:
    return uuid.uuid4().hex[:16]


def resolve_url_list(project_dir: Path, urls: list[str]) -> list[str]:
    out: list[str] = []
    for u in urls:
        if not u or not u.strip():
            raise HTTPException(400, "reference url is required")
        try:
            out.append(resolve_static_url_to_path(u, project_dir).as_posix())
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    return out


def ensure_existing_paths(paths: list[str], *, field_name: str) -> None:
    """Fail fast when request URLs resolve but files do not exist on disk."""
    for path_text in paths:
        path = Path(path_text)
        if not path.exists():
            raise HTTPException(404, f"{field_name} file not found: {path}")


def accepted_job_response(
    *,
    task_type: str,
    username: str,
    project: str,
    job_id: str,
) -> dict:
    return {
        "ok": True,
        "data": {
            "task_type": task_type,
            "job_id": job_id,
            "task_key": task_state_key(task_type, username, project, episode=0, scope=job_id),
        },
    }


def get_freezone_image_camera_options() -> dict:
    return FREEZONE_IMAGE_CAMERA_OPTIONS


def get_freezone_image_style_templates() -> list[dict]:
    return load_style_templates()


def get_freezone_image_style_manifest_version() -> str:
    """清单版本号,随下发接口一起给前端,方便排查图片/提示词对不上的情况。"""
    return get_style_manifest_version()


_ASSET_BASE_WARNED = False


def get_freezone_image_style_asset_base() -> str:
    """风格图片的地址前缀。

    图片不随仓库发布,必须由这个环境变量指向 OSS/CDN 前缀,前端按
    `<前缀>/<清单里的相对路径>` 拼绝对地址。留空则前端回落到同源
    `/style-gallery/`,而那个目录默认是空的 —— 图墙会显示占位块。
    """
    base = os.environ.get("STYLE_GALLERY_ASSET_BASE", "").strip()
    # 没配就是一整墙占位块,而前端没法区分「没配」和「图挂了」。这里出一条日志,
    # 让部署方在看到空图墙时能直接定位到是环境变量没配,而不是去查 CDN。
    # 只在首次下发时警告一次,避免每次拉清单都刷屏。
    global _ASSET_BASE_WARNED
    if not base and not _ASSET_BASE_WARNED:
        _ASSET_BASE_WARNED = True
        logger.warning(
            "STYLE_GALLERY_ASSET_BASE 未配置,风格图墙将只显示占位块。"
            "请把它指向存放封面/示例图的 OSS/CDN 前缀,"
            "并确认该域名已加进前端 CSP 的 img-src 白名单"
            "(frontend/docker/nginx.conf.template)。"
        )
    return base


def build_camera_prompt(camera: Optional[FreezoneImageCameraConfig]) -> str:
    if camera is None:
        return ""

    parts: list[str] = []
    if str(camera.camera_body or "").strip():
        parts.append(str(camera.camera_body).strip())
    if str(camera.lens or "").strip():
        parts.append(str(camera.lens).strip())
    if camera.focal_length_mm:
        parts.append(f"{int(camera.focal_length_mm)}mm")
    if str(camera.aperture or "").strip():
        parts.append(str(camera.aperture).strip())
    if not parts:
        return ""

    return (
        "Camera setup:\n"
        f"- {' | '.join(parts)}\n"
        "- Preserve this camera language in framing, lens feel, depth rendition, and overall optical character where applicable."
    )


def merge_prompt_with_camera(prompt: str, camera: Optional[FreezoneImageCameraConfig]) -> str:
    camera_block = build_camera_prompt(camera)
    base = (prompt or "").strip()
    if base and camera_block:
        return f"{base}\n\n{camera_block}"
    if camera_block:
        return camera_block
    return base


def resolve_freezone_image_style_template(style: Optional[FreezoneImageStyleConfig]) -> Optional[dict]:
    """未知 id 静默忽略,不报错。

    风格库换代后旧 id 会作废,已存画布节点里保存的旧 id 不应该让生成整个失败,
    降级成「这次不加风格」即可,前端 chip 也会回落显示「风格」。
    """
    if style is None:
        return None
    template_id = str(style.template_id or "").strip()
    if not template_id:
        return None
    for item in load_style_templates():
        if item["id"] == template_id:
            return item
    return None


def build_style_prompt(style: Optional[FreezoneImageStyleConfig]) -> str:
    template = resolve_freezone_image_style_template(style)
    if template is None:
        return ""
    return (
        "风格模板:\n"
        f"- {template['label']}\n"
        f"- {template['style_prompt']}"
    )


def merge_prompt_with_style_and_camera(
    prompt: str,
    style: Optional[FreezoneImageStyleConfig],
    camera: Optional[FreezoneImageCameraConfig],
) -> str:
    base = (prompt or "").strip()
    style_block = build_style_prompt(style)
    camera_block = build_camera_prompt(camera)
    parts = [part for part in [base, style_block, camera_block] if part]
    return "\n\n".join(parts)


def load_video_character_items_by_ids(project_dir: Path, ids: list[str]) -> list[dict]:
    if not ids:
        return []
    items = load_video_character_library(project_dir)
    mapping = {str(item.get("id")): item for item in items}
    missing = [item_id for item_id in ids if item_id not in mapping]
    if missing:
        raise HTTPException(404, f"video character library item not found: {missing[0]}")
    return [mapping[item_id] for item_id in ids]


def split_provider_and_model(
    provider: Optional[str],
    model: Optional[str],
    *,
    fallback_model: Optional[str] = None,
) -> tuple[Optional[str], Optional[str]]:
    """解析 Freezone 图片模型。"""
    model_text = str(model or "").strip()
    if model_text:
        if model_text in IMAGE_GENERATION_SELECTIONS:
            entry = IMAGE_GENERATION_SELECTIONS[model_text]
            return entry["provider"], entry["model"]

    if provider:
        return provider, model_text or fallback_model
    if model_text and "/" in model_text:
        provider_token, model_token = model_text.split("/", 1)
        if provider_token in SUPPORTED_FREEZONE_IMAGE_PROVIDERS:
            return provider_token, model_token or fallback_model
    return provider, model_text or fallback_model


def start_freezone_gen_job(
    *,
    username: str,
    project: str,
    project_dir: Path,
    output_dir: Path,
    prompt: str,
    aspect_ratio: str,
    image_size: str,
    reference_urls: list[str],
    camera: Optional[FreezoneImageCameraConfig],
    style: Optional[FreezoneImageStyleConfig],
    provider: Optional[str],
    model: Optional[str],
    quality: Optional[str],
    canvas_id: Optional[str] = None,
    node_id: Optional[str] = None,
) -> dict:
    reference_paths = resolve_url_list(project_dir, reference_urls)
    ensure_existing_paths(reference_paths, field_name="reference")

    raise HTTPException(503, "freezone gen task requires project task backend（当前 runner: Celery）")


def start_freezone_edit_job(
    *,
    username: str,
    project: str,
    project_dir: Path,
    output_dir: Path,
    prompt: str,
    base_url: str,
    extra_reference_urls: list[str],
    aspect_ratio: str,
    image_size: str,
    camera: Optional[FreezoneImageCameraConfig],
    style: Optional[FreezoneImageStyleConfig],
    provider: Optional[str],
    model: Optional[str],
    quality: Optional[str],
    canvas_id: Optional[str] = None,
    node_id: Optional[str] = None,
) -> dict:
    base_paths = resolve_url_list(project_dir, [base_url])
    if not base_paths:
        raise HTTPException(400, "base_url is required")
    ensure_existing_paths(base_paths, field_name="base")
    extra_paths = resolve_url_list(project_dir, extra_reference_urls)
    ensure_existing_paths(extra_paths, field_name="reference")

    raise HTTPException(503, "freezone edit task requires project task backend（当前 runner: Celery）")


def notes_suffix(*, style: str, notes: str, user_prompt: str) -> str:
    lines = [f"Style: {style}."]
    if notes.strip():
        lines.append(f"Extra notes: {notes.strip()}.")
    if user_prompt.strip():
        lines.append(f"User prompt:\n{user_prompt.strip()}")
    lines.extend(
        [
            "",
            "Hard requirements:",
            "- Production-ready SuperTale asset candidate.",
            "- No text, watermark, UI frame, contact sheet, or collage unless explicitly requested.",
            "- Preserve useful identity / scene / prop cues from references.",
        ]
    )
    return "\n".join(lines)


def infer_scene_id_from_master_path(path: Path, project_dir: Path) -> str:
    try:
        rel_parts = path.relative_to(project_dir).parts
    except ValueError:
        rel_parts = path.parts
    for index in range(len(rel_parts) - 1):
        if rel_parts[index] == "scenes" and index + 1 < len(rel_parts):
            return rel_parts[index + 1]
    return path.parent.name or "the target scene"


def build_scene_360_prompt(scene_id: str) -> str:
    normalized_scene_id = (scene_id or "").strip() or "the target scene"
    return (
        f"Generate a 360-degree equirectangular panorama image in exact 2:1 "
        f"aspect ratio for scene `{normalized_scene_id}`.\n\n"
        "INPUT IMAGE ROLE:\n"
        "- Reference image 1 = MASTER VISUAL BIBLE.\n"
        "- It controls art style, material style, linework, color palette, lighting mood, and fixed scene design.\n"
        "- Reference image 1 is NOT the final camera view.\n"
        "- Do NOT copy its single frontal composition. Use it only as visual/style/material evidence while constructing a full 360-degree continuous environment.\n\n"
        "LAYER MODE: FULL ENVIRONMENT\n"
        "- Generate the complete environment and fixed fixtures only.\n"
        "- No people, no characters, no story action, and no temporary story props.\n\n"
        "PROJECTION REQUIREMENTS:\n"
        "- Correct equirectangular spherical panorama projection.\n"
        "- Output must be one continuous 2:1 panorama, suitable for a VR/360 panorama viewer.\n"
        "- Camera is fixed at the center of the scene at normal human eye height.\n"
        "- Full 360-degree environment around the camera.\n"
        "- Left and right edges must connect seamlessly with no visible seam.\n"
        "- Horizon must be level and centered.\n"
        "- Use normal VR panorama projection: no single flat wide shot, no cubemap atlas, no borders, no multi-panel sheet.\n"
        "- Geometry must remain stable after spherical wrapping.\n"
        "- Ceiling and floor poles must be clean continuous surfaces, with no black holes, labels, mirrors, sliced objects, or heavy stretching.\n\n"
        "NEGATIVE REQUIREMENTS:\n"
        "- Not a normal wide-angle illustration.\n"
        "- Not fisheye lens.\n"
        "- Not cubemap faces.\n"
        "- No labels, no UI, no watermark.\n"
        "- No broken seam, no duplicated doorway at seam, no mirrored left/right halves.\n"
        "- No photorealism drift if the reference is stylized."
    )


def build_multi_view_prompt(body: FreezoneCharacterMultiViewRequest) -> str:
    preset_map = {
        "custom": "custom camera reposition",
        "fisheye": "fisheye angle",
        "oblique": "oblique angle",
        "front": "front-facing shot",
        "front_up": "front low-angle shot",
        "full_body": "full-body shot",
        "back": "back view shot",
    }
    shot_size_map = {
        "extreme_close_up": "extreme close-up",
        "close_up": "close-up",
        "medium_close": "medium close-up",
        "medium": "medium shot",
        "full_body": "full-body shot",
        "wide": "wide shot",
        "extreme_wide": "extreme wide shot",
    }
    preset_text = preset_map.get(body.preset, "custom camera reposition")
    shot_size_text = shot_size_map.get(body.shot_size, "medium shot")
    user_block = f"\nUser prompt:\n{body.prompt.strip()}" if body.prompt.strip() else ""
    return (
        "Reframe the provided source image into a new camera angle while preserving the same scene, "
        "same characters, same identities, same costume continuity, and same lighting logic unless explicitly changed.\n\n"
        f"Preset target: {preset_text}.\n"
        f"Horizontal rotation: {body.yaw_degrees:.1f} degrees.\n"
        f"Vertical tilt: {body.pitch_degrees:.1f} degrees.\n"
        f"Shot size: {shot_size_text}.\n"
        f"{user_block}\n\n"
        "Output requirements:\n"
        "- Keep the image as one single final frame, not a contact sheet.\n"
        "- Preserve facial identity and scene continuity.\n"
        "- Infer plausible unseen content when the requested angle reveals new areas.\n"
        "- Do not add text, UI, borders, watermark, or collage layout.\n"
        "- Keep the result production-ready and visually coherent."
    )


def _describe_color_temperature(kelvin: int | None) -> str | None:
    if kelvin is None:
        return None
    if kelvin < 2400:
        tone = "very warm candlelight / firelight"
    elif kelvin < 3500:
        tone = "warm tungsten / amber practical light"
    elif kelvin < 5000:
        tone = "soft warm white light"
    elif kelvin < 6200:
        tone = "neutral daylight-balanced white light"
    elif kelvin < 8000:
        tone = "cool white daylight"
    else:
        tone = "very cool blue-hour / overcast light"
    return f"{kelvin}K ({tone})"


def build_relight_prompt(body: FreezoneRelightRequest) -> str:
    base = (body.prompt or "").strip()
    reference_block = (
        "- Reference image 2 = lighting reference image.\n"
        "- Use it to transfer the lighting mood, contrast, exposure logic, shadow behavior, and color temperature.\n"
        if body.lighting_reference_url
        else "- No lighting reference image is attached. Infer the lighting design from the requested controls.\n"
    )
    smart_block = "enabled" if body.smart_mode else "disabled"
    rim_block = "enabled" if body.rim_light else "disabled"
    color_temperature = _describe_color_temperature(body.color_temperature_kelvin)
    color_temperature_control = (
        f"\n- Color temperature: {color_temperature}." if color_temperature else ""
    )
    prefix = f"""Relight the provided source image.

INPUT IMAGE ROLES:
- Reference image 1 = source image to be relit.
{reference_block}

RELIGHT CONTROLS:
- Scope: {body.scope}.
- Smart mode: {smart_block}.
- Brightness: {body.brightness}/100.
- Key light color / overall color tone: {body.color_hex}.{color_temperature_control}
- Key light direction: {body.key_light_direction}.
- Rim light: {rim_block}.

RELIGHTING CONTRACT:
- Keep the same scene, same subjects, same camera framing, and same composition.
- Preserve facial identity, costume continuity, and environment layout.
- Transfer or infer only the lighting characteristics: light direction, softness/hardness, contrast ratio, color temperature, shadow density, highlight behavior, and overall mood.
- Do not turn the image into a different scene.
- Do not add text, watermark, UI, borders, or collage layout.
- Keep the result production-ready and visually coherent."""
    return f"{prefix}\n\n{base}" if base else prefix


def build_template_edit_prompt(body: FreezoneTemplateEditRequest) -> str:
    return build_image_template_prompt(body.mode, body.prompt)


def build_image_template_prompt(
    mode: FreezoneImageTemplateMode, user_prompt: str, *, aspect_ratio: str | None = None
) -> str:
    """Legacy edits keep source framing. A generation uses the selected output canvas."""
    if aspect_ratio in ("auto", "original"):
        aspect_ratio = None
    user_block = f"\n\nUser prompt:\n{user_prompt.strip()}" if user_prompt.strip() else ""
    cell_layout = (
        f"Use the requested {aspect_ratio} aspect ratio for every cell."
        if aspect_ratio else "Each cell must preserve the source image aspect ratio and orientation."
    )
    frame_layout = (
        f"Adapt the framing to the requested {aspect_ratio} output canvas."
        if aspect_ratio else "Preserve the source image aspect ratio, canvas dimensions, and orientation exactly."
    )
    canvas = "output" if aspect_ratio else "existing"
    sheet = f"{aspect_ratio} design sheet" if aspect_ratio else "landscape design sheet"
    templates: dict[str, tuple[str, str]] = {
        "multi_camera_nine_grid": (
            "original",
            "Generate a libtv-style 3x3 director multi-camera contact sheet from the source image.\n\n"
            "Output requirements:\n"
            "- Final output must be one readable 3x3 grid contact sheet, not nine separate images.\n"
            "- Keep the same primary subject, same costume, same scene, same time moment, and same action.\n"
            "- Do not add new characters, new dialogue, new story events, or unrelated props.\n"
            f"- {cell_layout}\n"
            "- Do not crop each camera view into a different ratio.\n"
            "- Vary only camera coverage: shot size, camera height, lens distance, and angle.\n"
            "- Each panel must look like a usable director coverage frame from the same shot setup.\n"
            "- Add a small white label in the upper-left corner of every cell.\n"
            "- Use exactly these nine labels and shot types in reading order:\n"
            "  [KF1 | 3s | ELS] extreme long shot / full environment,\n"
            "  [KF2 | 2s | LS] long shot / full body,\n"
            "  [KF3 | 2s | MLS] medium long shot,\n"
            "  [KF4 | 2s | MS] medium shot,\n"
            "  [KF5 | 2s | MCU] medium close-up,\n"
            "  [KF6 | 2s | CU] close-up,\n"
            "  [KF7 | 1s | ECU] extreme close-up of the key hand/object/detail,\n"
            "  [KF8 | 2s | High-Angle] high-angle view,\n"
            "  [KF9 | 2s | Low-Angle] low-angle view.\n"
            "- Use thin dark grid lines between cells; no large white gutters, no decorative border.\n"
            "- Fill the whole output canvas; do not add black bars, letterboxing, UI, or watermark.\n"
            "- Preserve identity, costume, lighting mood, color tone, and scene continuity across all cells.",
        ),
        "story_pitch_four_grid": (
            "original",
            "Generate a 2x2 story pitch board from the source image.\n\n"
            "Output requirements:\n"
            "- Create four consecutive pitch frames that expand the current story moment.\n"
            "- Keep the same characters, scene, and dramatic context.\n"
            "- Emphasize clear story progression and emotional beats.\n"
            f"- {cell_layout}\n"
            "- Do not crop each story frame into a different ratio.\n"
            "- Arrange the four same-ratio frames in a clean 2x2 grid with thin dividers.\n"
            "- Fill the whole output canvas; do not add black bars, letterboxing, UI, or watermark.",
        ),
        "character_face_three_view": (
            "3:2",
            "Generate a clean three-view face sheet from the source image.\n\n"
            "Output requirements:\n"
            "- Show front view, three-quarter view, and side view of the same face.\n"
            "- Preserve facial identity, age, hairstyle, skin tone, and expression logic.\n"
            "- Use a clean reference-sheet style.\n"
            "- Final output must be a compact three-view face layout.",
        ),
        "product_three_view": (
            "3:2",
            "Generate a clean three-view product reference sheet from the source image.\n\n"
            "Output requirements:\n"
            "- Show front, side, and back/alternate view of the same product.\n"
            "- Preserve materials, silhouette, proportions, and key details.\n"
            "- Use a clean product reference layout with neutral presentation.\n"
            "- Final output must be a three-view sheet.",
        ),
        "storyboard_25_grid": (
            "original",
            "Generate a libtv-style 5x5 cinematic storyboard shot sequence from the source image.\n\n"
            "Output requirements:\n"
            "- Final output must be one readable 5x5 storyboard contact sheet, not 25 separate images.\n"
            "- Build a coherent shot progression around the same core event in the source image.\n"
            "- Do not create random variants, unrelated future scenes, or a new ending.\n"
            "- Preserve the visible subjects, identities, costumes/materials, environment, lighting mood, "
            "and key objects from the source image.\n"
            "- Adapt the sequence to the actual source content. Do not invent dialogue, extra characters, "
            "paper, weapons, vehicles, or props that are not visible or strongly implied.\n"
            "- Organize the 25 cells like an editable film sequence:\n"
            "  1-3 establishing coverage of the location, subject placement, and spatial relationship,\n"
            "  4-6 primary subject close-ups, detail views, or reaction shots when characters exist,\n"
            "  7-10 alternate angles, over-the-shoulder or eye-line coverage only when applicable,\n"
            "  11-15 step-by-step progression of the visible key action or the most plausible next micro-action,\n"
            "  16-19 inserts and extreme close-ups of visible key details: hands, face, eyes, object, "
            "texture, signage, machinery, landscape feature, or environment clue,\n"
            "  20-22 pause, reaction, consequence, or atmospheric detail beats,\n"
            "  23-25 restrained resolution frames that stay in the same scene and subject context.\n"
            "- Mix shot types deliberately: wide, medium, close-up, extreme close-up, insert, reaction/detail. "
            "Use OTS only when the source contains a valid over-shoulder relationship.\n"
            "- Avoid repeating the same two-shot or portrait composition across many cells.\n"
            "- Number each cell unobtrusively in the upper-left corner from 1 to 25.\n"
            f"- {cell_layout}\n"
            "- Do not crop each storyboard frame into a different ratio.\n"
            "- Arrange the twenty-five same-ratio frames in a clean 5x5 grid with thin dividers.\n"
            "- Fill the whole output canvas; do not add black bars, letterboxing, UI, or watermark.",
        ),
        "cinematic_light_correction": (
            "original",
            "Cinematically refine the source image lighting.\n\n"
            "Output requirements:\n"
            "- Improve light hierarchy, shadow structure, exposure balance, and atmosphere.\n"
            f"- {frame_layout}\n"
            "- Keep the same scene, same characters, and same camera framing.\n"
            "- Do not turn the image into a different composition.\n"
            f"- Fill the whole {canvas} canvas; do not add black bars, borders, or letterboxing.\n"
            "- Final output must remain a single frame with no collage, UI, watermark, or text.",
        ),
        "character_three_view_generation": (
            "16:9",
            "Generate a clean character three-view sheet from the source image.\n\n"
            "Output requirements:\n"
            "- Show front, side, and back/full-figure view of the same character.\n"
            "- Preserve face identity, body proportions, costume details, and style.\n"
            "- Keep the presentation clean and reference-friendly.\n"
            "- Final output must be a three-view character sheet.",
        ),
        "scene_setting_sheet": (
            "16:9",
            "Generate a libtv-style scene setting sheet (environment design sheet) from the source image.\n\n"
            "Output requirements:\n"
            f"- Final output must be one single {sheet}, not several separate images.\n"
            "- Use a dark neutral background with thin light dividers; keep it flat, clean, "
            "and readable like a production art bible page.\n"
            "- Keep the scene identity from the source image: architecture, materials, color tone, "
            "lighting mood, scale, and art style must stay consistent in every block.\n"
            "- Do not invent a different location, and do not add characters as the subject "
            "unless they already exist in the source image.\n"
            "- Put a short title block in the upper-left corner: the scene name on one line, "
            "and two or three lines of scene background notes under it.\n"
            "- Lay out exactly these eight numbered blocks, each with a small heading label:\n"
            "  1 scene key visual: the largest panel, a finished wide establishing view of the scene,\n"
            "  2 mood concept sketches: two or three loose thumbnail sketches of the same scene,\n"
            "  3 color and material reference: color swatches plus close-up material/texture chips,\n"
            "  4 scene viewpoint reference: the same scene from other angles, such as aerial, "
            "eye level, and low angle,\n"
            "  5 architecture and structure design: structural breakdown of the main building or "
            "terrain, with plan or section style callouts,\n"
            "  6 set prop design: four to six isolated props that belong to this scene,\n"
            "  7 vegetation and nature design: isolated plants, rocks, water, or terrain elements "
            "of this scene,\n"
            "  8 atmosphere variants: the same scene at different times of day or weather, "
            "such as day, dusk, night, rain or fog.\n"
            "- Number the blocks visibly and keep the reading order stable.\n"
            "- Write the title, headings, and captions in the same language as the user prompt; "
            "use Chinese when the user prompt is empty.\n"
            "- Fill the whole output canvas; do not add black bars, letterboxing, UI, or watermark.",
        ),
        "image_projection_after_3s": (
            "original",
            "Create a future keyframe from the source image, as if this is a libtv-style "
            "frame projection 3 seconds later in a video.\n\n"
            "Output requirements:\n"
            "- Preserve character identity, costume, environment, art style, and story continuity.\n"
            f"- {frame_layout}\n"
            f"- Fill the whole {canvas} canvas; do not add black bars, borders, or letterboxing.\n"
            "- Do not make a near-duplicate or simple retouch of the source image.\n"
            "- Create a clear time jump: the subject must be in a different action phase, "
            "body pose, walking position, hand position, gaze, and object placement.\n"
            "- Within the same frame size, use plausible camera pan, tilt, push, pull, or subject "
            "relocation to make the temporal change obvious.\n"
            "- Allow doors, props, cloth, hair, shadows, and nearby environment details to change "
            "according to the action, while keeping spatial continuity coherent.\n"
            "- The projected moment should feel like a real adjacent video frame, not a retouched still.\n"
            "- Final output must be one single frame with no collage, UI, watermark, or text.",
        ),
        "image_projection_before_5s": (
            "original",
            "Create a past keyframe from the source image, as if this is a libtv-style "
            "frame projection 5 seconds before in a video.\n\n"
            "Output requirements:\n"
            "- Preserve character identity, costume, environment, art style, and story continuity.\n"
            f"- {frame_layout}\n"
            f"- Fill the whole {canvas} canvas; do not add black bars, borders, or letterboxing.\n"
            "- Do not make a near-duplicate or simple retouch of the source image.\n"
            "- Create a clear earlier setup: the subject must be in a different action phase, "
            "body pose, walking position, hand position, gaze, and object placement.\n"
            "- Within the same frame size, use plausible camera pan, tilt, push, pull, or subject "
            "relocation to make the earlier moment obvious.\n"
            "- Allow doors, props, cloth, hair, shadows, and nearby environment details to change "
            "according to the preceding action, while keeping spatial continuity coherent.\n"
            "- The projected moment should feel like a real adjacent video frame, not a retouched still.\n"
            "- Final output must be one single frame with no collage, UI, watermark, or text.",
        ),
    }
    template = templates.get(mode)
    if not template:
        raise HTTPException(400, f"unsupported template edit mode: {mode}")
    _, prompt = template
    return f"{prompt}{user_block}"


def template_edit_aspect_ratio(mode: str) -> str:
    ratios: dict[str, str] = {
        "multi_camera_nine_grid": "original",
        "story_pitch_four_grid": "original",
        "character_face_three_view": "3:2",
        "product_three_view": "3:2",
        "storyboard_25_grid": "original",
        "cinematic_light_correction": "original",
        "character_three_view_generation": "16:9",
        "scene_setting_sheet": "16:9",
        "image_projection_after_3s": "original",
        "image_projection_before_5s": "original",
    }
    return ratios.get(mode, "16:9")


def parse_aspect_ratio(value: str) -> tuple[int, int]:
    text = str(value or "").strip().replace("-", ":").replace(" ", "")
    try:
        w_text, h_text = text.split(":", 1)
        w = int(w_text)
        h = int(h_text)
    except (AttributeError, TypeError, ValueError) as exc:
        raise HTTPException(400, f"invalid aspect_ratio: {value!r}") from exc
    if w <= 0 or h <= 0:
        raise HTTPException(400, f"invalid aspect_ratio: {value!r}")
    return w, h


def prepare_padded_outpaint_base(
    *,
    source_path: Path,
    project_dir: Path,
    target_aspect_ratio: str,
) -> Path:
    """先给原图补白到更大的画布，再让基于 edit 的 outpaint 能向外扩展。"""
    from PIL import Image

    src = source_path
    if not src.exists():
        raise HTTPException(404, f"source not found: {src}")

    target_w_ratio, target_h_ratio = parse_aspect_ratio(target_aspect_ratio)
    with Image.open(src) as image:
        image_rgba = image.convert("RGBA")
        width, height = image_rgba.size
        if width <= 0 or height <= 0:
            raise HTTPException(400, f"invalid source image size: {src}")

        current_ratio = width / height
        target_ratio = target_w_ratio / target_h_ratio
        if abs(current_ratio - target_ratio) < 1e-4:
            return src

        if current_ratio > target_ratio:
            canvas_width = width
            canvas_height = max(height, round(width / target_ratio))
        else:
            canvas_height = height
            canvas_width = max(width, round(height * target_ratio))

        canvas = Image.new("RGBA", (canvas_width, canvas_height), (255, 255, 255, 0))
        offset_x = (canvas_width - width) // 2
        offset_y = (canvas_height - height) // 2
        canvas.alpha_composite(image_rgba, (offset_x, offset_y))

        padded_name = safe_upload_filename(f"outpaint_base_{src.stem}.png")
        padded_path = uploads_dir(project_dir) / padded_name
        padded_path.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(padded_path, format="PNG")
        return padded_path


def resolve_outpaint_aspect_ratio(source_path: Path, target_aspect_ratio: str) -> str:
    if str(target_aspect_ratio or "").strip().lower() != "original":
        return target_aspect_ratio
    from math import gcd

    from PIL import Image

    with Image.open(source_path) as image:
        width, height = image.size
    if width <= 0 or height <= 0:
        raise HTTPException(400, f"invalid source image size: {source_path}")

    normalized_gcd = gcd(width, height)
    normalized_ratio = f"{width // normalized_gcd}:{height // normalized_gcd}"
    supported_ratios = {
        "1:1",
        "3:2",
        "2:3",
        "16:9",
        "9:16",
        "5:4",
        "4:5",
        "4:3",
        "3:4",
        "21:9",
        "9:21",
        "1:3",
        "3:1",
        "2:1",
        "1:2",
    }
    if normalized_ratio in supported_ratios:
        return normalized_ratio

    current_ratio = width / height
    closest_ratio = min(
        supported_ratios,
        key=lambda ratio: abs((parse_aspect_ratio(ratio)[0] / parse_aspect_ratio(ratio)[1]) - current_ratio),
    )
    return closest_ratio


def build_outpaint_prompt() -> str:
    return (
        "Extend the existing image outward beyond its current borders. "
        "Preserve the original composition, subject identity, style, and camera framing in the center. "
        "Fill only the newly added outer canvas areas naturally and seamlessly. "
        "Do not crop, stretch, or replace the original visible content."
    )


def build_redraw_prompt(prompt: str) -> str:
    base = (prompt or "").strip()
    prefix = (
        "Redraw and refine the provided image while preserving the core composition, subject identity, "
        "camera angle, and scene intent unless the prompt explicitly asks for changes."
    )
    return f"{prefix}\n\n{base}" if base else prefix


def build_erase_prompt() -> str:
    return (
        "Remove the content inside the masked region and fill it in naturally. "
        "Preserve the surrounding composition, subject identity, lighting, perspective, and image style. "
        "The regenerated area must blend seamlessly with nearby pixels and should not leave obvious "
        "repair traces, repeated textures, or artifacts."
    )


def build_upscale_prompt() -> str:
    return (
        "Upscale and restore the image while preserving the original composition, subject identity, "
        "lighting, perspective, and style. Improve sharpness, edge definition, material detail, "
        "skin and fabric texture fidelity, and overall clarity naturally. Do not redesign the image, "
        "change the framing, alter the subject, or introduce extra objects, text, watermark, or artifacts."
    )


def resolve_upscale_dimensions(source_path: Path, scale_factor: int) -> tuple[int, int]:
    from PIL import Image

    with Image.open(source_path) as image:
        width, height = image.size
    if width <= 0 or height <= 0:
        raise HTTPException(400, f"invalid source image size: {source_path}")
    return width * scale_factor, height * scale_factor
