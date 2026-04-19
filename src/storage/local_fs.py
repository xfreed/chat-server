"""Content-addressed local filesystem storage."""
from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import aiofiles
import aiofiles.os

from src.core.config import settings


@dataclass
class StorageResult:
    sha256: str
    storage_path: str  # relative path like "ab/abcdef1234..."
    size: int
    mime: str
    kind: Literal["file", "image"]


def _compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _resolve_uploads_dir(uploads_dir: str | None) -> Path:
    base = uploads_dir if uploads_dir is not None else settings.uploads_dir
    return Path(base)


def _guess_mime(filename: str) -> str:
    mime, _ = mimetypes.guess_type(filename)
    return mime or "application/octet-stream"


def _validate_image(data: bytes, max_dim: int = 10000) -> None:
    """Open image with PIL and check dimensions. Raises ValueError on failure."""
    import io

    from PIL import Image

    try:
        img = Image.open(io.BytesIO(data))
        img.verify()  # raises on corrupt image
        # Re-open after verify (verify closes the file)
        img = Image.open(io.BytesIO(data))
        width, height = img.size
    except Exception as exc:
        raise ValueError(f"Invalid image: {exc}") from exc

    if width > max_dim or height > max_dim:
        raise ValueError(
            f"Image dimensions {width}x{height} exceed maximum {max_dim}x{max_dim}"
        )


async def save_upload(
    data: bytes,
    filename: str,
    *,
    uploads_dir: str | None = None,
) -> StorageResult:
    """Hash, validate size/mime/image, write to content-addressed path."""
    mime = _guess_mime(filename)
    kind: Literal["file", "image"] = "image" if mime.startswith("image/") else "file"

    # Size guards
    size = len(data)
    if kind == "image":
        if size > settings.max_image_size:
            raise ValueError(
                f"Image size {size} bytes exceeds maximum {settings.max_image_size} bytes"
            )
    else:
        if size > settings.max_file_size:
            raise ValueError(
                f"File size {size} bytes exceeds maximum {settings.max_file_size} bytes"
            )

    # Image validation (CPU-bound — run in thread)
    if kind == "image":
        await asyncio.to_thread(_validate_image, data)

    # Content addressing
    digest = _compute_sha256(data)
    bucket = digest[:2]
    storage_path = f"{bucket}/{digest}"

    base_dir = _resolve_uploads_dir(uploads_dir)
    bucket_dir = base_dir / bucket
    file_path = base_dir / storage_path

    # Create bucket directory if needed
    await aiofiles.os.makedirs(str(bucket_dir), exist_ok=True)

    # Deduplication: skip write if file already exists
    if not await aiofiles.os.path.exists(str(file_path)):
        async with aiofiles.open(str(file_path), "wb") as fh:
            await fh.write(data)

    return StorageResult(
        sha256=digest,
        storage_path=storage_path,
        size=size,
        mime=mime,
        kind=kind,
    )


def get_file_path(storage_path: str, *, uploads_dir: str | None = None) -> Path:
    """Return absolute Path for a storage_path. Does NOT check existence."""
    base_dir = _resolve_uploads_dir(uploads_dir)
    return (base_dir / storage_path).resolve()


async def delete_file(storage_path: str, *, uploads_dir: str | None = None) -> None:
    """Delete file from disk. Ignore if not found."""
    file_path = get_file_path(storage_path, uploads_dir=uploads_dir)
    try:
        await aiofiles.os.remove(str(file_path))
    except FileNotFoundError:
        pass
    except OSError as exc:
        # If path doesn't exist at all, ignore; re-raise other OS errors
        if not os.path.exists(str(file_path)):
            pass
        else:
            raise exc
