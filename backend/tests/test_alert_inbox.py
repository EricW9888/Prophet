"""Alerts stay readable inside Prophet, with the watch they are about."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from investos.api.routes.notification import router
from investos.config import settings
from investos.db import get_session
from investos.models.notification import (
    PushNotificationDelivery,
    PushNotificationEvent,
    PushSubscription,
)
from investos.models.watcher import ActiveWatcher
from investos.services.push_notification import PushNotificationService


@pytest.fixture
async def session(monkeypatch):
    # Push is off: the alert must still be recorded and readable.
    monkeypatch.setattr(settings, "WEB_PUSH_ENABLED", False)
    engine = create_async_engine(settings.SQLALCHEMY_DATABASE_URI, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        async with AsyncSession(bind=connection, expire_on_commit=False) as session:
            await session.execute(delete(PushNotificationDelivery))
            await session.execute(delete(PushSubscription))
            await session.execute(delete(PushNotificationEvent))
            yield session
        if transaction.is_active:
            await transaction.rollback()
    await engine.dispose()


def _watch(**overrides):
    values = dict(
        id=uuid4(),
        source="test",
        ticker="SYNTH",
        condition_type="price_below",
        condition_params_json={"threshold": 3},
        objective="Reassess below $3",
        adjustment_plan="Read the latest filing before acting.",
        status="triggered",
        is_active=False,
        triggered_at=datetime(2026, 12, 8, 5, 29, tzinfo=UTC),
        trigger_detail="Closed at $2.91, below $3.",
    )
    values.update(overrides)
    return ActiveWatcher(**values)


async def test_an_alert_is_kept_with_its_watch_when_push_is_off(session):
    watch = _watch()
    session.add(watch)
    await session.flush()
    service = PushNotificationService(session)
    assert await service.enqueue_watch_transition(watch) == 0
    session.add(
        PushNotificationEvent(
            event_key=f"test:{uuid4()}",
            category="test",
            title="Device test",
            body="Device test",
            navigate_path="/settings",
        )
    )
    await session.flush()

    inbox = await service.inbox()
    assert inbox["unread"] == 1
    assert inbox["has_more"] is False
    [alert] = inbox["items"]
    assert alert["status"] == "triggered"
    assert alert["headline"] == "Reassess below $3"
    assert alert["ticker"] == "SYNTH"
    assert alert["what_happened"] == "Closed at $2.91, below $3."
    assert alert["plan"] == "Read the latest filing before acting."
    assert alert["url"] == f"/watch/{watch.id}"
    assert alert["read"] is False

    assert await service.mark_read() == 1
    inbox = await service.inbox()
    assert inbox["unread"] == 0
    assert inbox["items"][0]["read"] is True


async def test_inbox_pages_and_marks_chosen_alerts_through_the_api(session):
    watches = [_watch(status="expired", trigger_detail=None) for _ in range(3)]
    session.add_all(watches)
    await session.flush()
    for watch in watches:
        await PushNotificationService(session).enqueue_watch_transition(watch)
    await session.flush()

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: session
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000"
    ) as client:
        first = (await client.get("/notifications/inbox?limit=2")).json()
        assert len(first["items"]) == 2 and first["has_more"] is True
        assert first["items"][0]["status"] == "expired"
        # No trigger detail: the generic alert text is shown instead.
        assert first["items"][0]["what_happened"]
        chosen = first["items"][0]["id"]
        marked = await client.post("/notifications/inbox/read", json={"ids": [chosen]})
        assert marked.json() == {"marked": 1}
        after = (await client.get("/notifications/inbox")).json()
        assert after["unread"] == 2
