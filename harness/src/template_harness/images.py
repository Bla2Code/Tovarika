"""Decode an untrusted still image once and prepare both authoring inputs."""

import io
import os
import stat
import struct
import tempfile
import warnings
from pathlib import Path

from PIL import Image, ImageOps

MAX_BYTES = 25 * 1024 * 1024
MAX_PIXELS = 25_000_000
MAX_EDGE = 16_384
REFERENCE_BUDGET = 100 * 1024
FORMATS = ("PNG", "JPEG", "WEBP")


class ImageError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _read(source: Path) -> bytes:
    if any(part.startswith(".env") or part == "openai_api_key" for part in source.parts):
        raise ImageError("unsafe_source")
    if source.resolve().is_relative_to("/run/secrets") or any(
        p.is_symlink() for p in source.parents
    ):
        raise ImageError("unsafe_source")
    # Do not follow a replacement symlink or block on a named pipe during intake.
    if not stat.S_ISREG(source.lstat().st_mode):
        raise ImageError("unsafe_source")
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ImageError("unsafe_source")
        if info.st_size > MAX_BYTES:
            raise ImageError("image_too_large")
        data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ImageError("image_too_large")
        return data


def _decode(data: bytes) -> Image.Image:
    try:
        with warnings.catch_warnings():
            # Metadata warnings can contain untrusted strings.
            warnings.simplefilter("ignore", UserWarning)
            with Image.open(io.BytesIO(data), formats=FORMATS) as probe:
                if max(probe.size) > MAX_EDGE or probe.width * probe.height > MAX_PIXELS:
                    raise ImageError("image_too_large")
                if getattr(probe, "n_frames", 1) != 1:
                    raise ImageError("animated_image")
                probe.verify()

            # verify() invalidates the image. Reopen the same bytes for full decoding.
            with Image.open(io.BytesIO(data), formats=FORMATS) as image:
                ImageOps.exif_transpose(image, in_place=True)
                clean = image.convert("RGBA" if image.has_transparency_data else "RGB")
                clean.info.clear()
                return clean
    except Image.DecompressionBombError:
        raise ImageError("image_too_large") from None
    except (OSError, SyntaxError, ValueError, TypeError, IndexError, OverflowError, struct.error):
        raise ImageError("invalid_image") from None


def _write(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as tmp:
        tmp.write(data)
        tmp.close()
        os.replace(tmp.name, path)


def prepare(source: Path, work: Path) -> tuple[Path, Path]:
    """Return the sanitized Codex input and the final, uncropped catalog reference."""
    work.mkdir(parents=True, exist_ok=True)
    png, webp = work / "input.png", work / "reference.webp"
    if work.is_symlink() or source.resolve() in {png.resolve(), webp.resolve()}:
        raise ImageError("unsafe_source")
    with _decode(_read(source)) as image:
        image.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        image.save(output, "PNG")
        _write(png, output.getvalue())
        image.thumbnail((512, 512), Image.Resampling.LANCZOS)
        # Keep text legible even if a complex image exceeds the soft size budget.
        for quality in (88, 82, 76, 70):
            output = io.BytesIO()
            image.save(output, "WEBP", quality=quality, method=6)
            if output.tell() <= REFERENCE_BUDGET:
                break
        _write(webp, output.getvalue())
    return png, webp
