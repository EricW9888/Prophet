import re
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    case,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, TimestampMixin, utcnow

RESEARCH_CAPTURE_ORIGINS = ("direct_page", "provider_raw_content")
SOURCE_AUTHORITY = r"(?i)^https?://([^/?#@]+)(?:[/?#]|$)"


class RawEvidence(TimestampMixin, Base):
    __tablename__ = "raw_evidence"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    source_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sources.id"), index=True)
    source_item_type: Mapped[str] = mapped_column(String)
    external_id: Mapped[Optional[str]] = mapped_column(
        String, nullable=True, index=True
    )

    title: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    raw_content_ref: Mapped[Optional[str]] = mapped_column(
        String, nullable=True
    )  # object-store key
    content_hash: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    url: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    author: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    metadata_json: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    is_processed: Mapped[bool] = mapped_column(Boolean, default=False)

    @hybrid_property
    def display_title(self) -> str | None:
        metadata = self.metadata_json or {}
        page_title = str(metadata.get("page_title") or "").strip()
        if page_title:
            return page_title
        if (
            self.title
            and self.title == metadata.get("search_title")
            and metadata.get("content_origin") in RESEARCH_CAPTURE_ORIGINS
        ):
            host = re.match(SOURCE_AUTHORITY, self.url or "")
            if host is not None:
                return f"Captured source from {host[1]}"
        return self.title

    @display_title.expression
    def display_title(cls):
        authority = func.substring(cls.url, SOURCE_AUTHORITY)
        return func.coalesce(
            func.nullif(func.btrim(cls.metadata_json["page_title"].astext), ""),
            case(
                (
                    (cls.title == cls.metadata_json["search_title"].astext)
                    & cls.metadata_json["content_origin"].astext.in_(
                        RESEARCH_CAPTURE_ORIGINS
                    )
                    & authority.is_not(None),
                    func.concat("Captured source from ", authority),
                ),
            ),
            cls.title,
        )


class SourceItem(Base):
    """The processed verison of RawEvidence"""

    __tablename__ = "source_items"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    raw_evidence_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("raw_evidence.id"), unique=True
    )
    source_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sources.id"), index=True)

    extracted_text: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    summary: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    processing_status: Mapped[str] = mapped_column(String, default="pending")


class EvidenceProcessingState(Base):
    """Durable stage state for one raw evidence item."""

    __tablename__ = "evidence_processing_states"
    __table_args__ = (
        UniqueConstraint(
            "raw_evidence_id", name="uq_evidence_processing_states_raw_evidence"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    raw_evidence_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("raw_evidence.id", ondelete="CASCADE")
    )
    content_status: Mapped[str] = mapped_column(String, default="completed")
    transcript_status: Mapped[str] = mapped_column(String, default="not_applicable")
    extraction_status: Mapped[str] = mapped_column(
        String, default="pending", index=True
    )
    investment_object_status: Mapped[str] = mapped_column(String, default="pending")
    cleanup_status: Mapped[str] = mapped_column(String, default="not_applicable")
    extraction_attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    next_extraction_attempt_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    last_extraction_attempt_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    extraction_completed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    planning_seen_extraction_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    persisted_object_count: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    history_json: Mapped[list] = mapped_column(JSONB, default=list)
    source_text_state_json: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    subject_refresh_json: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    next_subject_refresh_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ResearchDiscoveryObservation(Base):
    """A provisional search observation, separate from attributable evidence."""

    __tablename__ = "research_discovery_observations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    provider: Mapped[str] = mapped_column(String, index=True)
    request_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    query: Mapped[str] = mapped_column(String, index=True)
    effective_query: Mapped[str] = mapped_column(String)
    search_title: Mapped[str] = mapped_column(String)
    result_rank: Mapped[int] = mapped_column(Integer)
    result_title: Mapped[str] = mapped_column(String)
    url: Mapped[str] = mapped_column(String, index=True)
    snippet: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    content_kind: Mapped[str] = mapped_column(String)
    outcome: Mapped[str] = mapped_column(String, index=True)
    evidence_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        ForeignKey("raw_evidence.id"), nullable=True, index=True
    )
    subject_type: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    subject_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    subject_name: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    metadata_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
