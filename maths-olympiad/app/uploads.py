"""Validated file uploads (question papers, answer sheets) + authenticated download."""
import secrets
from pathlib import Path

from fastapi import HTTPException, UploadFile
from fastapi.responses import FileResponse

from . import config


class UploadError(ValueError):
    """Message is safe to show to the user."""


async def save_upload(file: UploadFile) -> tuple[str, str]:
    """Validate extension, size and magic bytes; store under a random name. Returns (stored, original)."""
    original = Path(file.filename or "").name[:120]
    ext = Path(original).suffix.lower()
    if ext not in config.ALLOWED_UPLOADS:
        raise UploadError("Only PDF, PNG or JPG files are allowed.")
    limit = config.MAX_UPLOAD_MB * 1024 * 1024
    data = await file.read(limit + 1)
    if not data:
        raise UploadError("The file is empty.")
    if len(data) > limit:
        raise UploadError(f"File is larger than {config.MAX_UPLOAD_MB} MB.")
    if not data.startswith(config.ALLOWED_UPLOADS[ext]):
        raise UploadError("File contents do not match its extension.")
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    stored = f"{secrets.token_hex(16)}{ext}"
    (config.UPLOAD_DIR / stored).write_bytes(data)
    return stored, original


def delete_upload(stored: str | None) -> None:
    if stored:
        (config.UPLOAD_DIR / Path(stored).name).unlink(missing_ok=True)


def file_response(stored: str, download_name: str) -> FileResponse:
    path = config.UPLOAD_DIR / Path(stored).name  # .name blocks path traversal
    if not path.is_file():
        raise HTTPException(404, "File not found.")
    return FileResponse(path, filename=download_name, content_disposition_type="inline")
