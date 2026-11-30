from io import BytesIO

import pytest
from PIL import Image

from app.core.errors import DomainValidationError
from app.services.avatar import prepare_avatar


def photo(fmt="PNG", size=(640, 480)):
    output = BytesIO()
    Image.new("RGB", size, "red").save(output, format=fmt)
    return output.getvalue()


def test_avatar_normalized_to_square_webp():
    result = prepare_avatar(photo())
    image = Image.open(BytesIO(result))
    assert image.format == "WEBP"
    assert image.size == (480, 480)
    assert not image.getexif()


@pytest.mark.parametrize(
    "data",
    [b"broken", photo(size=(4097, 1)), b"x" * (5 * 1024 * 1024 + 1)],
    ids=["broken", "dimensions", "bytes"],
)
def test_invalid_avatar_rejected(data):
    with pytest.raises(DomainValidationError):
        prepare_avatar(data)


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_avatar_strips_metadata_and_applies_orientation(fmt):
    output = BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    exif[270] = "private metadata"
    Image.new("RGB", (800, 600), "blue").save(output, format=fmt, exif=exif)
    normalized = Image.open(BytesIO(prepare_avatar(output.getvalue())))
    assert normalized.size == (512, 512)
    assert not normalized.getexif()
    assert "icc_profile" not in normalized.info


def test_animated_image_rejected():
    output = BytesIO()
    Image.new("RGB", (32, 32), "red").save(
        output,
        format="WEBP",
        save_all=True,
        append_images=[Image.new("RGB", (32, 32), "blue")],
        duration=100,
        loop=0,
    )
    with pytest.raises(DomainValidationError):
        prepare_avatar(output.getvalue())


@pytest.mark.parametrize("damage", ["missing_iend", "broken_crc"])
def test_avatar_rejects_png_with_damaged_structure(damage):
    data = photo()
    if damage == "missing_iend":
        data = data[:-12]
    else:
        chunk_type = data.index(b"IDAT")
        chunk_size = int.from_bytes(data[chunk_type - 4 : chunk_type], "big")
        crc = chunk_type + 4 + chunk_size
        data = data[:crc] + bytes([data[crc] ^ 0xFF]) + data[crc + 1 :]
    with pytest.raises(DomainValidationError):
        prepare_avatar(data)
