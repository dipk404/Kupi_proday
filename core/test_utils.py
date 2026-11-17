"""
core/test_utils.py

Общие помощники тестов. `make_test_image` создаёт корректный PNG в памяти:
формы и API принимают фото только при создании, поэтому почти каждому тесту
создания объявления или запроса нужен файл.
"""

import io

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image


def make_test_image(name="photo.png", size=(10, 10), color=(255, 0, 0), image_format="PNG"):
    """Корректное изображение для multipart-загрузки в форме или API."""
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format=image_format)
    return SimpleUploadedFile(
        name,
        buffer.getvalue(),
        content_type=f"image/{image_format.lower()}",
    )
