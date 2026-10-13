from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image, features

from app.config import settings
from app.memory_images import InvalidMemoryImage, normalize_memory_image
from app.memory_storage import DisabledMemoryStorage, LocalMemoryStorage, S3MemoryStorage, StorageObjectNotFound, StorageUnavailableError, create_memory_storage


def test_local_storage_write_read_delete_and_traversal(tmp_path):
    storage = LocalMemoryStorage(tmp_path / "root")
    source = tmp_path / "source"; source.write_bytes(b"normalized")
    storage.put_file("memory-moments/1/item.jpg", source, "image/jpeg")
    assert storage.read_bytes("memory-moments/1/item.jpg") == b"normalized"
    storage.delete("memory-moments/1/item.jpg")
    with pytest.raises(StorageObjectNotFound): storage.read_bytes("memory-moments/1/item.jpg")
    for key in ("../escape", "/absolute", "memory-moments/../escape", "bad\\path"):
        with pytest.raises(ValueError): storage.put_file(key, source, "image/jpeg")


def test_disabled_storage_and_environment_defaults(tmp_path):
    disabled = DisabledMemoryStorage()
    with pytest.raises(StorageUnavailableError): disabled.read_bytes("memory-moments/1/x.jpg")
    assert create_memory_storage(replace(settings, memory_storage_backend="disabled")).available is False
    assert create_memory_storage(replace(settings, app_env="test", memory_storage_backend="local", memory_storage_local_dir=str(tmp_path))).available is True
    with pytest.raises(RuntimeError):
        create_memory_storage(replace(settings, app_env="shared-dev", memory_storage_backend="local", memory_storage_local_dir=str(tmp_path)))


def test_s3_adapter_uses_private_object_operations(tmp_path):
    client = Mock(); client.get_object.return_value = {"Body": Mock(read=Mock(return_value=b"content"))}
    source = tmp_path / "image"; source.write_bytes(b"content")
    storage = S3MemoryStorage(bucket="private", client=client)
    storage.put_file("memory-moments/1/id.jpg", source, "image/jpeg")
    client.upload_file.assert_called_once_with(str(source), "private", "memory-moments/1/id.jpg", ExtraArgs={"ContentType": "image/jpeg"})
    assert storage.read_bytes("memory-moments/1/id.jpg") == b"content"
    storage.delete("memory-moments/1/id.jpg")
    client.delete_object.assert_called_once_with(Bucket="private", Key="memory-moments/1/id.jpg")


@pytest.mark.parametrize("format_name,mime", [("JPEG", "image/jpeg"), ("PNG", "image/png"), ("WEBP", "image/webp")])
def test_image_normalization_records_metadata_and_strips_exif(tmp_path, format_name, mime):
    if format_name == "WEBP" and not features.check("webp"):
        pytest.skip("Pillow build has no WEBP support")
    source = tmp_path / ("input." + format_name.lower())
    image = Image.new("RGBA" if format_name == "PNG" else "RGB", (3000, 1200), "red")
    kwargs = {"exif": Image.Exif()}
    kwargs["exif"][0x010E] = "private metadata"
    image.save(source, format=format_name, **kwargs)
    result = normalize_memory_image(source, mime, max_pixels=5_000_000, max_dimension=2560)
    try:
        assert result.width == 2560 and result.height == 1024
        assert result.size_bytes == result.path.stat().st_size
        assert len(result.sha256) == 64
        with Image.open(result.path) as stored:
            assert not stored.getexif()
    finally:
        result.path.unlink()



def test_exif_orientation_is_applied_without_preserving_metadata(tmp_path):
    source = tmp_path / "rotated.jpg"
    exif = Image.Exif(); exif[0x0112] = 6; exif[0x010E] = "private metadata"
    Image.new("RGB", (20, 10), "green").save(source, "JPEG", exif=exif)
    result = normalize_memory_image(source, "image/jpeg", max_pixels=1000, max_dimension=2560)
    try:
        assert (result.width, result.height) == (10, 20)
        with Image.open(result.path) as stored: assert not stored.getexif()
    finally:
        result.path.unlink()


def test_image_validation_rejects_spoof_and_pixel_limit(tmp_path):
    source = tmp_path / "image"; Image.new("RGB", (20, 20)).save(source, format="PNG")
    with pytest.raises(InvalidMemoryImage): normalize_memory_image(source, "image/jpeg", max_pixels=1000, max_dimension=2560)
    with pytest.raises(InvalidMemoryImage): normalize_memory_image(source, "image/png", max_pixels=100, max_dimension=2560)
    source.write_bytes(b"not an image")
    with pytest.raises(InvalidMemoryImage): normalize_memory_image(source, "image/png", max_pixels=1000, max_dimension=2560)
