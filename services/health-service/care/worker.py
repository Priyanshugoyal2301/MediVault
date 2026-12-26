"""PostgreSQL-backed document queue. Leases recover work after process restarts."""
import asyncio
import uuid
from datetime import timedelta
from time import monotonic

from sqlalchemy import and_, or_, select

from packages.shared_utils import get_logger
from ..core.config import get_settings
from ..db.models import Report
from ..db.session import _SessionLocal
from .models import StorageDeletion, now

logger = get_logger(__name__)
_DELETION_RETRY_SECONDS = 30
_MAX_DEFERRED_DELETIONS = 128


async def _delete_once(settings, deferred: dict[uuid.UUID, float]) -> bool:
    from ..routers.reports import _get_storage

    # Cooldowns are bounded and local to this worker. The durable outbox row,
    # not this map, is authoritative and remains eligible after a restart.
    current = monotonic()
    for deletion_id, due in list(deferred.items()):
        if due <= current:
            del deferred[deletion_id]
    chosen_id = None
    try:
        async with _SessionLocal() as db:
            query = select(StorageDeletion)
            if deferred:
                query = query.where(StorageDeletion.id.not_in(tuple(deferred)))
            deletion = await db.scalar(query.order_by(
                StorageDeletion.created_at, StorageDeletion.id
            ).with_for_update(skip_locked=True).limit(1))
            if deletion is None:
                return False
            chosen_id = deletion.id
            await _get_storage(settings).delete(deletion.storage_path)
            await db.delete(deletion)
            await db.commit()
            return True
    except asyncio.CancelledError:
        raise
    except Exception as error:
        # The session has exited. If the selected row still exists, retry its
        # idempotent deletion; never drop it merely because storage failed.
        if chosen_id is None:
            raise
        if len(deferred) >= _MAX_DEFERRED_DELETIONS:
            deferred.pop(next(iter(deferred)))
        deferred[chosen_id] = monotonic() + _DELETION_RETRY_SECONDS
        logger.error("Document deletion deferred: %s", type(error).__name__)
        return False


async def run_once(deferred: dict[uuid.UUID, float] | None = None):
    from ..routers.reports import _trigger_parse

    settings = get_settings()
    if deferred is None:
        deferred = {}
    deletion_processed = await _delete_once(settings, deferred)
    # A successful or failed deletion never prevents an independent OCR claim.
    async with _SessionLocal() as db:
        row = await db.scalar(select(Report).where(or_(Report.parsed_status == "pending", and_(
            Report.parsed_status == "processing", Report.processing_started_at < now() - timedelta(minutes=5)
        ))).order_by(Report.uploaded_at).with_for_update(skip_locked=True).limit(1))
        if row is None:
            return deletion_processed
        row.parsed_status = "processing"
        row.processing_started_at = now()
        row.processing_token = uuid.uuid4()
        args = dict(report_id=str(row.id), owner_id=str(row.owner_id), storage_path=row.storage_path,
                    mime_type=row.mime_type, locale="en-IN", document_kind=row.document_kind,
                    processing_token=str(row.processing_token),expected_sha256=row.content_sha256)
        await db.commit()
    await _trigger_parse(**args, ai_service_url=settings.ai_service_base_url, db_url=settings.async_db_url)
    return True


async def worker_loop():
    deferred: dict[uuid.UUID, float] = {}
    while True:
        try:
            if not await run_once(deferred):
                await asyncio.sleep(2)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.error("Document worker unavailable: %s", type(error).__name__)
            await asyncio.sleep(5)
