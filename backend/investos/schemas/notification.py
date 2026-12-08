from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class PushSubscriptionKeys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=256)
    auth: str = Field(min_length=1, max_length=256)


class PushSubscriptionCreate(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2048)
    keys: PushSubscriptionKeys


class PushSubscriptionEndpointRequest(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2048)


class PushNotificationStatusResponse(BaseModel):
    enabled: bool
    ready: bool
    sender_contact_saved: bool = False
    configuration_error: str | None = None
    application_server_key: str | None = None
    active_subscription_count: int


class PushSenderContactUpdate(BaseModel):
    sender_contact: str | None = Field(max_length=512)


class PushSubscriptionResponse(BaseModel):
    subscription_id: UUID
    active: bool


class PushNotificationTestResponse(BaseModel):
    status: str
    sent: bool


class ForegroundNotificationEvent(BaseModel):
    title: str
    body: str
    url: str
    tag: str


class InboxAlert(BaseModel):
    id: UUID
    created_at: datetime
    read: bool
    status: str
    headline: str
    ticker: str | None
    what_happened: str | None
    plan: str | None
    happened_at: datetime | None
    url: str


class AlertInbox(BaseModel):
    items: list[InboxAlert]
    unread: int
    has_more: bool


class AlertReadRequest(BaseModel):
    ids: list[UUID] | None = None


class ForegroundNotificationPage(BaseModel):
    enabled: bool
    items: list[ForegroundNotificationEvent]
    next_cursor: str | None
    has_more: bool
