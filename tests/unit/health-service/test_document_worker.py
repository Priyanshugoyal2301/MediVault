"""Document-worker fairness checks; database and storage I/O are mocked."""
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.fixture
def harness(monkeypatch):
    monkeypatch.setenv("POSTGRES_PASSWORD", "fixture-only-password")
    monkeypatch.setenv("POSTGRES_HOST", "127.0.0.1")
    from services.health_service.care import worker
    from services.health_service.routers import reports

    clock = [100.0]
    settings = SimpleNamespace(
        ai_service_base_url="http://localhost.invalid", async_db_url="fixture-db"
    )
    storage = SimpleNamespace(delete=AsyncMock())
    parse = AsyncMock()
    sessions = MagicMock()
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    monkeypatch.setattr(worker, "monotonic", lambda: clock[0], raising=False)
    monkeypatch.setattr(worker, "_SessionLocal", sessions)
    monkeypatch.setattr(reports, "_get_storage", lambda _: storage)
    monkeypatch.setattr(reports, "_trigger_parse", parse)
    return SimpleNamespace(worker=worker, settings=settings, storage=storage,
                           parse=parse, sessions=sessions, clock=clock)


def session(row):
    context = MagicMock()
    db = SimpleNamespace(scalar=AsyncMock(return_value=row), delete=AsyncMock(),
                         commit=AsyncMock())
    context.__aenter__ = AsyncMock(return_value=db)
    context.__aexit__ = AsyncMock(return_value=False)
    return context, db


def deletion():
    return SimpleNamespace(id=uuid.uuid4(), storage_path="fictional/test-original")


def report():
    return SimpleNamespace(id=uuid.uuid4(), owner_id=uuid.uuid4(),
                           storage_path="fictional/other-original", mime_type="image/png",
                           document_kind="report", content_sha256="a" * 64,
                           parsed_status="pending", processing_token=None)


def params(db):
    return db.scalar.await_args.args[0].compile().params


@pytest.mark.asyncio
async def test_successful_deletion_and_ocr_in_same_pass(harness):
    h = harness
    original, pending = deletion(), report()
    dc, ddb = session(original)
    rc, rdb = session(pending)
    h.sessions.side_effect = [dc, rc]
    deferred = {}
    assert await h.worker.run_once(deferred) is True
    h.storage.delete.assert_awaited_once_with(original.storage_path)
    ddb.delete.assert_awaited_once_with(original)
    ddb.commit.assert_awaited_once()
    dc.__aexit__.assert_awaited_once()
    rdb.commit.assert_awaited_once()
    rc.__aexit__.assert_awaited_once()
    assert pending.parsed_status == "processing"
    assert isinstance(pending.processing_token, uuid.UUID)
    h.parse.assert_awaited_once_with(
        report_id=str(pending.id), owner_id=str(pending.owner_id),
        storage_path=pending.storage_path, mime_type=pending.mime_type,
        locale="en-IN", document_kind=pending.document_kind,
        processing_token=str(pending.processing_token), expected_sha256=pending.content_sha256,
        ai_service_url=h.settings.ai_service_base_url, db_url=h.settings.async_db_url,
    )
    assert deferred == {}


@pytest.mark.asyncio
async def test_legacy_call_shape_still_processes_ocr_after_delete(harness):
    h = harness
    dc, _ = session(deletion())
    rc, _ = session(report())
    h.sessions.side_effect = [dc, rc]
    assert await h.worker.run_once() is True
    h.parse.assert_awaited_once()


@pytest.mark.asyncio
async def test_legacy_call_shape_still_processes_ocr_after_delete_error(harness):
    h = harness
    dc, _ = session(deletion())
    rc, _ = session(report())
    h.sessions.side_effect = [dc, rc]
    h.storage.delete.side_effect = OSError()
    assert await h.worker.run_once() is True
    h.parse.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_deletion_preserved_and_next_ocr_progresses(harness, caplog):
    h = harness
    original, pending = deletion(), report()
    dc, ddb = session(original)
    rc, rdb = session(pending)
    h.sessions.side_effect = [dc, rc]
    h.storage.delete.side_effect = OSError("fictional-sensitive-error")
    deferred = {}
    assert await h.worker.run_once(deferred) is True
    ddb.delete.assert_not_awaited()
    ddb.commit.assert_not_awaited()
    assert dc.__aexit__.await_args.args[0] is OSError
    assert deferred == {original.id: 130.0}
    rdb.commit.assert_awaited_once()
    h.parse.assert_awaited_once()
    assert "Document deletion deferred: OSError" in caplog.text
    assert "fictional-sensitive-error" not in caplog.text
    assert original.storage_path not in caplog.text


@pytest.mark.asyncio
async def test_failed_object_commit_keeps_retry_and_ocr_progress(harness):
    h = harness
    original, pending = deletion(), report()
    dc, ddb = session(original)
    rc, _ = session(pending)
    h.sessions.side_effect = [dc, rc]
    ddb.commit.side_effect = RuntimeError("fictional-db-commit-failure")
    deferred = {}
    assert await h.worker.run_once(deferred) is True
    h.storage.delete.assert_awaited_once_with(original.storage_path)
    ddb.delete.assert_awaited_once_with(original)
    assert dc.__aexit__.await_args.args[0] is RuntimeError
    assert deferred == {original.id: 130.0}
    h.parse.assert_awaited_once()


@pytest.mark.asyncio
async def test_deferred_id_excluded_later_record_can_be_deleted(harness):
    h = harness
    bad, good = deletion(), deletion()
    dc, ddb = session(good)
    rc, _ = session(None)
    h.sessions.side_effect = [dc, rc]
    deferred = {bad.id: 130.0}
    assert await h.worker.run_once(deferred) is True
    assert any(isinstance(value, list) and value == [bad.id]
               for value in params(ddb).values())
    h.storage.delete.assert_awaited_once_with(good.storage_path)
    assert deferred == {bad.id: 130.0}
    h.parse.assert_not_awaited()


@pytest.mark.asyncio
async def test_retry_eligible_at_deadline(harness):
    h = harness
    original = deletion()
    dc, ddb = session(original)
    rc, _ = session(None)
    h.sessions.side_effect = [dc, rc]
    h.clock[0] = 130.0
    deferred = {original.id: 130.0}
    assert await h.worker.run_once(deferred) is True
    assert not any(isinstance(v, list) for v in params(ddb).values())
    h.storage.delete.assert_awaited_once_with(original.storage_path)
    assert deferred == {}


@pytest.mark.asyncio
async def test_failure_without_ocr_progress_reports_idle(harness):
    h = harness
    dc, ddb = session(deletion())
    rc, _ = session(None)
    h.sessions.side_effect = [dc, rc]
    h.storage.delete.side_effect = OSError()
    assert await h.worker.run_once({}) is False
    ddb.delete.assert_not_awaited()
    h.parse.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_work_reports_idle(harness):
    h = harness
    dc, _ = session(None)
    rc, _ = session(None)
    h.sessions.side_effect = [dc, rc]
    assert await h.worker.run_once({}) is False
    h.storage.delete.assert_not_awaited()
    h.parse.assert_not_awaited()


@pytest.mark.asyncio
async def test_storage_cancellation_propagates(harness):
    h = harness
    dc, ddb = session(deletion())
    h.sessions.side_effect = [dc]
    h.storage.delete.side_effect = asyncio.CancelledError()
    deferred = {}
    with pytest.raises(asyncio.CancelledError):
        await h.worker.run_once(deferred)
    ddb.delete.assert_not_awaited()
    h.parse.assert_not_awaited()
    assert deferred == {}


@pytest.mark.asyncio
async def test_database_query_failure_propagates_before_selection(harness):
    h = harness
    dc, ddb = session(None)
    h.sessions.side_effect = [dc]
    ddb.scalar.side_effect = RuntimeError("fixture database unavailable")
    deferred = {}
    with pytest.raises(RuntimeError):
        await h.worker.run_once(deferred)
    assert deferred == {}
    h.storage.delete.assert_not_awaited()
    h.parse.assert_not_awaited()


@pytest.mark.asyncio
async def test_backoff_state_is_bounded(harness):
    h = harness
    dc, _ = session(original := deletion())
    rc, _ = session(None)
    h.sessions.side_effect = [dc, rc]
    h.storage.delete.side_effect = OSError()
    deferred = {uuid.uuid4(): 130.0 for _ in range(h.worker._MAX_DEFERRED_DELETIONS)}
    assert await h.worker.run_once(deferred) is False
    assert len(deferred) == h.worker._MAX_DEFERRED_DELETIONS
    assert deferred[original.id] == 130.0


@pytest.mark.asyncio
async def test_worker_loop_retains_cooldowns_and_sleeps_when_idle(harness, monkeypatch):
    h = harness
    visited = []
    marker = uuid.uuid4()

    async def run_once(deferred):
        visited.append(deferred)
        if len(visited) == 1:
            deferred[marker] = 130.0
            return False
        assert deferred == {marker: 130.0}
        raise asyncio.CancelledError()

    sleep = AsyncMock()
    monkeypatch.setattr(h.worker, "run_once", run_once)
    monkeypatch.setattr(h.worker, "asyncio", SimpleNamespace(
        sleep=sleep, CancelledError=asyncio.CancelledError
    ))
    with pytest.raises(asyncio.CancelledError):
        await h.worker.worker_loop()
    assert visited[0] is visited[1]
    sleep.assert_awaited_once_with(2)
