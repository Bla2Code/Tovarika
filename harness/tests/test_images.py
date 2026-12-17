from pathlib import Path

import pytest
from PIL import Image, PngImagePlugin

from template_harness import images


def test_rotate_before_resizing_and_strip_metadata(tmp_path: Path):
    source = tmp_path / "photo.jpg"
    exif = Image.Exif()
    exif[274] = 6
    exif[270] = "description"
    with Image.new("RGB", (1024, 768), "red") as image:
        image.paste("blue", (512, 0, 1024, 768))
        image.save(source, exif=exif, comment=b"comment")
    original = source.read_bytes()
    png, webp = images.prepare(source, tmp_path / "work")
    assert source.read_bytes() == original
    assert (png.name, webp.name) == ("input.png", "reference.webp")
    assert webp.stat().st_size <= images.REFERENCE_BUDGET
    for path, size, fmt in [(png, (768, 1024), "PNG"), (webp, (384, 512), "WEBP")]:
        with Image.open(path) as output:
            assert output.format == fmt
            assert output.size == size
            assert output.getpixel((5, 5))[0] > 240
            assert output.getpixel((5, output.height - 5))[2] > 240
            assert not output.getexif()
            assert "comment" not in output.info


def test_transparency_metadata_and_repeated_conversion(tmp_path: Path):
    source = tmp_path / "original"
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Notes", "internal note")
    with Image.new("RGBA", (241, 127), (0, 40, 90, 80)) as image:
        image.save(source, "PNG", pnginfo=metadata)
    work = tmp_path / "work"
    png, webp = images.prepare(source, work)
    for path in (png, webp):
        with Image.open(path) as image:
            assert image.size == (241, 127)
            assert image.getpixel((0, 0))[3] == 80
            assert "Notes" not in image.info
    before = webp.read_bytes()
    images.prepare(source, work)
    assert webp.read_bytes() == before


def test_webp_input_is_scaled_proportionally(tmp_path: Path):
    source = tmp_path / "landscape.webp"
    with Image.new("RGB", (2560, 1280), "orange") as image:
        image.save(source)
    png, webp = images.prepare(source, tmp_path / "work")
    with Image.open(png) as clean, Image.open(webp) as reference:
        assert clean.size == (2048, 1024)
        assert reference.size == (512, 256)


@pytest.mark.parametrize("kind", ["invalid", "truncated", "wrong_format", "animated", "link"])
def test_unsafe_and_invalid_inputs_do_not_create_outputs(tmp_path: Path, kind: str):
    source = tmp_path / "input.png"
    work = tmp_path / "work"
    error = "invalid_image"
    with Image.new("RGB", (21, 34), "yellow") as image:
        if kind == "invalid":
            source.write_bytes(b"invalid data")
        elif kind == "truncated":
            image.save(source)
            source.write_bytes(source.read_bytes()[:45])
        elif kind == "wrong_format":
            image.save(source, "GIF")
        elif kind == "animated":
            image.save(source, save_all=True, append_images=[Image.new("RGB", image.size)])
            error = "animated_image"
        else:
            image.save(tmp_path / "real.png")
            source.symlink_to(tmp_path / "real.png")
            error = "unsafe_source"
    with pytest.raises(images.ImageError) as exc:
        images.prepare(source, work)
    assert exc.value.code == error
    assert not (work / "input.png").exists()
    assert not (work / "reference.webp").exists()


@pytest.mark.parametrize("limit", ["MAX_BYTES", "MAX_EDGE", "MAX_PIXELS"])
def test_reject_large_inputs_before_decode(tmp_path: Path, monkeypatch, limit: str):
    source = tmp_path / "image.jpg"
    with Image.new("RGB", (40, 55), "green") as image:
        image.save(source)
    monkeypatch.setattr(images, limit, 20)
    monkeypatch.setattr(Image.Image, "load", lambda *_: pytest.fail("unexpected decode"))
    with pytest.raises(images.ImageError, match="image_too_large"):
        images.prepare(source, tmp_path / "work")
