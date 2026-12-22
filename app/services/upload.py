import asyncio
import logging
from typing import BinaryIO
from uuid import UUID

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.storage import ObjectStorage
from app.core.errors import EmptyFileError, ObjectStorageError, PayloadTooLargeError
from app.db.base import Base


logger = logging.getLogger(__name__)


async def measure_upload(file: UploadFile, max_bytes: int) -> int:
    def measure(content: BinaryIO) -> int:
        content.seek(0, 2)
        size = content.tell()
        content.seek(0)
        return size

    size = await asyncio.to_thread(measure, file.file)
    if size == 0:
        raise EmptyFileError
    if size > max_bytes:
        raise PayloadTooLargeError(max_bytes)
    return size


async def discard_unsaved_upload(
        session: AsyncSession,
        storage: ObjectStorage,
        model: type[Base],
        row_id: UUID,
        object_key: str,
) -> None:
    """Delete an uploaded file after its row failed to save, unless the row was saved after all.

    A commit can reach the database and still raise (the connection can drop before the
    reply), so the file is deleted only once the row is known to be missing. When that
    cannot be checked the file is kept: an orphan file is cheaper than a row without its file.
    """
    try:
        await session.rollback()
        saved = await session.scalar(select(model.id).where(model.id == row_id)) is not None
    except Exception:
        logger.exception("Could not check whether %s %s was saved; keeping %s", model.__name__, row_id, object_key)
        return
    if saved:
        return
    try:
        await storage.delete(object_key)
    except ObjectStorageError:
        logger.exception("Failed to remove orphan upload %s", object_key)
