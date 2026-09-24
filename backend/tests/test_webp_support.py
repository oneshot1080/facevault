import io
import cv2
import numpy as np
import pytest
from pathlib import Path
from PIL import Image

from facevault.core.ingestion_service import _imread_unicode
from facevault.core.file_hash import sha256_file
from facevault.config import IMAGE_EXTENSIONS
from facevault.engine.face_engine import FaceEngine


def test_webp_in_configuration_and_engine():
    assert ".webp" in IMAGE_EXTENSIONS
    assert ".webp" in FaceEngine.SUPPORTED_EXT


def test_imread_unicode_reads_webp(tmp_path):
    # Create a test webp image
    img = np.zeros((120, 160, 3), dtype=np.uint8)
    img[20:80, 30:100] = [128, 64, 255]

    webp_path = tmp_path / "test_sample.webp"
    ok, buf = cv2.imencode(".webp", img)
    assert ok
    webp_path.write_bytes(buf.tobytes())

    loaded = _imread_unicode(str(webp_path))
    assert loaded is not None
    assert loaded.shape == (120, 160, 3)
    # Check that pixel colors match closely (lossless/lossy within tolerance)
    assert np.allclose(loaded[40, 50], [128, 64, 255], atol=10)


def test_pillow_opens_webp_for_staging_preview(tmp_path):
    img = Image.new("RGB", (150, 150), color=(100, 150, 200))
    webp_path = tmp_path / "sample_preview.webp"
    img.save(webp_path, format="WEBP")

    with Image.open(webp_path) as opened:
        assert opened.format == "WEBP"
        thumb = opened.copy()
        thumb.thumbnail((64, 64))
        preview_out = tmp_path / "preview.jpg"
        thumb.save(preview_out, format="JPEG")
        assert preview_out.is_file()
        assert preview_out.stat().st_size > 0
