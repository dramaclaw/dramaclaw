"""Native NewAPI image outputs and local conversion jobs."""

from __future__ import annotations

import asyncio
import io
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image


async def _convert(
    command: list[str], output: Path, *, timeout: float, max_bytes: int
) -> Path:
    if not shutil.which(command[0]):
        raise RuntimeError("本地转换服务暂不可用，请稍后重试。")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.stem + ".partial" + output.suffix)
    command = [str(temporary) if item == str(output) else item for item in command]
    process = await asyncio.create_subprocess_exec(
        *command, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
    )
    try:
        await asyncio.wait_for(process.wait(), timeout)
        if (
            process.returncode
            or not temporary.is_file()
            or not 0 < temporary.stat().st_size <= max_bytes
        ):
            raise RuntimeError("素材转换失败或结果过大，请尝试更简单的素材。")
        temporary.replace(output)
        return output
    except BaseException:
        if process.returncode is None:
            process.kill()
            await process.wait()
        temporary.unlink(missing_ok=True)
        raise


async def transcode_gif(source: Path, output: Path) -> Path:
    if not source.is_file() or source.stat().st_size > 200 * 1024 * 1024:
        raise ValueError("视频不存在或超过转换大小限制。")
    filters = "fps=12,scale=480:-2:flags=lanczos,split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=3"
    try:
        return await _convert(
            [
                "ffmpeg",
                "-y",
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                "mov,matroska,webm,avi",
                "-i",
                str(source),
                "-t",
                "15",
                "-vf",
                filters,
                "-an",
                "-loop",
                "0",
                str(output),
            ],
            output,
            timeout=120,
            max_bytes=30 * 1024 * 1024,
        )
    except asyncio.TimeoutError as exc:
        raise ValueError("GIF 转换超时，请重试。") from exc


def validate_source_image(source: Path) -> None:
    if not source.is_file() or source.stat().st_size > 20 * 1024 * 1024:
        raise ValueError("图片不存在或超过转换大小限制。")
    try:
        with Image.open(source) as image:
            width, height = image.size
            if width * height > 24_000_000:
                raise ValueError("图片过大，请使用较小的图片。")
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("无法读取图片。") from exc


async def vectorize_image(source: Path, output: Path) -> Path:
    validate_source_image(source)
    try:
        return await _convert(
            [
                "vtracer",
                str(source),
                str(output),
                "--preset",
                "poster",
                "--simplify",
                "1.5",
            ],
            output,
            timeout=90,
            max_bytes=12 * 1024 * 1024,
        )
    except asyncio.TimeoutError as exc:
        raise ValueError("图片细节过于复杂，转换超时，请使用更简单的图片。") from exc


DERIVED_IMAGE_MODELS = ("LingShan-G26-Fast", "LingShan-G26-Pro")
# The gateway checks a single frame (>= 655360 pixels). The provider checks
# the full 3x3 sheet (<= 3840 per edge and <= 8294400 pixels). Align to 16px.
DERIVED_IMAGE_DIMENSIONS = {
    "1:1": (832, 832),
    "16:9": (1104, 624),
    "9:16": (624, 1104),
    "4:3": (960, 720),
    "3:4": (720, 960),
    "3:2": (1008, 672),
    "2:3": (672, 1008),
    "4:5": (768, 960),
    "5:4": (960, 768),
    "21:9": (1264, 544),
}

_SVG_NS = "{http://www.w3.org/2000/svg}"
_SVG_SHAPES = {"path", "circle", "ellipse", "line", "polyline", "polygon", "rect", "text"}
_SVG_ELEMENTS = _SVG_SHAPES | {
    "svg",
    "g",
    "defs",
    "title",
    "desc",
    "clipPath",
    "mask",
    "linearGradient",
    "radialGradient",
    "stop",
    "pattern",
    "tspan",
    "symbol",
    "use",
}


def validate_derived_output(kind: str, data: bytes) -> None:
    """Reject wrong formats and active or externally linked SVG documents."""
    if kind == "gif":
        if not data or len(data) > 30 * 1024 * 1024:
            raise ValueError("GIF 为空或过大")
        try:
            with Image.open(io.BytesIO(data), formats=["GIF"]) as image:
                if image.width * image.height > 1_000_000:
                    raise ValueError("GIF 尺寸过大")
                for i in range(17):
                    try:
                        image.seek(i)
                    except EOFError:
                        if i < 2:
                            raise ValueError("模型未返回动态 GIF")
                        return
                    image.load()
                raise ValueError("GIF 帧数过多")
        except (OSError, Image.DecompressionBombError) as exc:
            raise ValueError("模型未返回有效的 GIF") from exc

    if kind != "svg" or not data or len(data) > 12 * 1024 * 1024:
        raise ValueError("SVG 为空或过大")
    try:
        xml = data.decode("utf-8-sig").strip()
        declaration = re.match(r"^<\?xml\s+[^?]*\?>", xml)
        if declaration:
            if "encoding" in declaration[0] and not re.search(
                r"""encoding\s*=\s*['"]utf-8['"]""", declaration[0], re.I
            ):
                raise ValueError("SVG 必须使用 UTF-8 编码")
            xml = xml[declaration.end() :]
        if "<!DOCTYPE" in xml or "<?" in xml:
            raise ValueError("不支持的 SVG 声明")
        root = ET.fromstring(xml)
    except (UnicodeError, ET.ParseError) as exc:
        raise ValueError("模型未返回有效的 SVG") from exc
    if root.tag != _SVG_NS + "svg":
        raise ValueError("模型未返回 SVG")
    has_shape = False
    for element in root.iter():
        tag = element.tag.removeprefix(_SVG_NS)
        if not element.tag.startswith(_SVG_NS) or tag not in _SVG_ELEMENTS:
            raise ValueError("SVG 包含不支持的元素")
        has_shape |= tag in _SVG_SHAPES
        for name, value in element.attrib.items():
            local = name.split("}")[-1].lower()
            if local.startswith("on") or local in {"base", "src"}:
                raise ValueError("SVG 包含不支持的属性")
            if local == "href" and not value.strip().startswith("#"):
                raise ValueError("SVG 包含外部引用")
            # Allow local paint/clip references, but no escaped CSS URLs.
            rest = re.sub(r"url\(\s*['\"]?#[\w.:-]+['\"]?\s*\)", "", value, flags=re.I)
            if re.search(r"url\s*\(|@import|/\*|\\", rest, re.I):
                raise ValueError("SVG 包含不支持的样式")
    if not has_shape:
        raise ValueError("SVG 没有矢量内容")


def write_derived_output(output: Path, kind: str, data: bytes) -> None:
    validate_derived_output(kind, data)
    file = tempfile.NamedTemporaryFile(dir=output.parent, delete=False)
    temporary = Path(file.name)
    try:
        with file:
            file.write(data)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
