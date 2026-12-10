import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, utcnow


class ModelCall(Base):
    """One model route attempt, including its result and timing."""

    __tablename__ = "model_calls"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    # The Prophet function that asked, e.g. "services.briefing.refresh_briefing".
    caller: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # The work it was for: a background job's name, or "chat".
    job: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    role: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # A connection's name, or None for the main provider.
    connection: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    provider: Mapped[str] = mapped_column(String)
    model: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # "ok", or why it did not answer (an exception type or HTTP status).
    outcome: Mapped[str] = mapped_column(String)
    input_chars: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    output_chars: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # What Prophet's own checks found in the answer, by kind of work, e.g.
    # {"relationships": {"proposed": 9, "kept": 6, "rejected": 3}}.
    checks: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
