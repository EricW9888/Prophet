"""Tell whoever a watch's transition is for."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from investos.models.watcher import ActiveWatcher
from investos.services.push_notification import PushNotificationService


async def announce_watch_transition(
    session: AsyncSession, watcher: ActiveWatcher
) -> None:
    """Record the alert or record for the reader, and wake the watch's paper run.

    A paper run's own watch goes back to that run, whose next checkpoint reads
    it; for the reader it is only a record. The caller commits.
    """
    from investos.services.shadow import ShadowService

    await PushNotificationService(session).enqueue_watch_transition(watcher)
    await ShadowService(session).queue_watch_transition(watcher)
