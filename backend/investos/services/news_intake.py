"""Cheap, model-independent discovery; fetched articles use normal evidence gates."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit
from uuid import NAMESPACE_URL, uuid4, uuid5

import feedparser
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy import text as sql_text
from sqlalchemy import true, tuple_, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import aliased

from investos.config import settings
from investos.core.dates import parse_publication_datetime
from investos.core.research_providers import normalize_search_results
from investos.core.uploads import UploadTooLargeError
from investos.core.url_security import UrlFetchNetworkError, fetch_public_text
from investos.models.evidence import (
    EvidenceProcessingState,
    RawEvidence,
    ResearchDiscoveryObservation,
)
from investos.models.news import PublisherFeed
from investos.schemas.evidence import RawEvidenceCreate
from investos.services.company_filings import FOLLOWED_FILINGS_FEED_URL
from investos.services.edgar_intake import is_edgar_current_report, record_edgar_items
from investos.services.ingestion import (
    FetchedUrlDocument,
    IngestionService,
    SourceContentUnavailable,
    _html_to_text,
)
from investos.services.market_release_evidence import government_release_context
from investos.services.source_learning import SourceLearningService

FEED_PROVIDER = "publisher_feed"
RECENT_CONTEXT_LIMIT = 12
NON_CURRENT_FEED_OUTCOMES = (
    "superseded_by_feed_update",
    "publication_unverified",
    "publication_outside_window",
    "feed_update_outside_window",
)


def _feed_time_basis(published, updated, *, earliest, latest):
    if published is not None and earliest <= published <= latest:
        return "publisher_feed_publication"
    if updated is not None and earliest <= updated <= latest:
        return "publisher_feed_updated"
    return None


def _entry_version(row):
    return row.url, (row.metadata_json or {}).get("content_hash") or str(row.id)


def _publisher_host(observation):
    return func.lower(func.split_part(observation.query, "/", 3))


def _publisher_position(order_by):
    return func.row_number().over(
        partition_by=_publisher_host(ResearchDiscoveryObservation), order_by=order_by
    )


def parse_feed(text: str) -> list[dict]:
    # Passing bytes, not a URL, keeps all networking inside the SSRF/size guard.
    parsed = feedparser.parse(
        io.BytesIO(text.encode("utf-8")),
        response_headers={"content-type": "application/xml; charset=utf-8"},
    )
    if not parsed.get("version") or parsed.get("bozo"):
        raise ValueError("Publisher did not return a well-formed supported feed.")
    entries = parsed.entries[:200]
    updates = {dict.get(entry, "updated") for entry in entries}
    publications = {dict.get(entry, "published") for entry in entries} - {None}
    # Some feeds stamp a retrieval time onto all entries, even though the
    # feed's own update clock still points to the last editorial change.
    shared_update = None
    if len(updates) == 1 and len(publications) > 1:
        entry_update = next(iter(updates))
        entry_time = parse_publication_datetime(entry_update)
        feed_time = parse_publication_datetime(dict.get(parsed.feed, "updated"))
        if entry_time and feed_time and entry_time > feed_time:
            shared_update = entry_update
    observations = {}
    for rank, entry in enumerate(entries, 1):
        title = _html_to_text(str(entry.get("title") or "")).strip()
        summary = _html_to_text(str(entry.get("summary") or ""))[:4000]
        normalized = normalize_search_results(
            FEED_PROVIDER,
            [
                {
                    "title": title,
                    "url": entry.get("link"),
                    "content": summary,
                    "published_date": dict.get(entry, "published"),
                }
            ],
        )
        if not normalized:
            continue
        row = normalized[0]
        row.update(
            {
                "updated_date": None if shared_update else dict.get(entry, "updated"),
                "feed_rank": rank,
            }
        )
        if shared_update:
            row["batch_updated_date"] = shared_update
        observations.setdefault(row["url"], row)
    return list(observations.values())


class NewsIntakeService:
    def __init__(self, session):
        self.session = session

    async def ensure_defaults(self):
        await self.session.execute(
            sql_text(
                "SELECT pg_advisory_xact_lock(hashtext('prophet:publisher-feeds'))"
            )
        )
        existing = set(await self.session.scalars(select(PublisherFeed.url)))
        for url in settings.NEWS_FEED_URLS[:20]:
            if url in existing or len(existing) >= 20:
                continue
            target = urlsplit(url)
            name = target.hostname or "Publisher feed"
            if name == "www.sec.gov" and target.path == "/cgi-bin/browse-edgar":
                form = parse_qs(target.query).get("type", [None])[0]
                name = (
                    f"SEC EDGAR {form} filings" if form else "SEC EDGAR latest filings"
                )
            await self.session.execute(
                insert(PublisherFeed)
                .values(
                    id=uuid5(NAMESPACE_URL, "prophet:publisher-feed:" + url),
                    url=url,
                    name=name,
                    enabled=True,
                    last_status="not_checked",
                    entry_count=0,
                    new_count=0,
                    created_at=datetime.now(UTC),
                )
                .on_conflict_do_nothing(index_elements=[PublisherFeed.url])
            )
            existing.add(url)
        await self.session.commit()

    async def poll_feeds(self):
        await self.ensure_defaults()
        now = datetime.now(UTC)
        feeds = list(
            await self.session.scalars(
                select(PublisherFeed)
                .where(
                    PublisherFeed.enabled.is_(True),
                    # Filled by the followed-company filing reader, not fetched.
                    PublisherFeed.url != FOLLOWED_FILINGS_FEED_URL,
                    or_(
                        PublisherFeed.next_poll_at.is_(None),
                        PublisherFeed.next_poll_at <= now,
                    ),
                    or_(
                        PublisherFeed.lease_until.is_(None),
                        PublisherFeed.lease_until <= now,
                    ),
                )
                .order_by(
                    PublisherFeed.next_poll_at.asc().nullsfirst(), PublisherFeed.id
                )
                .limit(20)
                .with_for_update(skip_locked=True)
            )
        )
        for feed in feeds:
            feed.lease_until = now + timedelta(minutes=3)
        await self.session.commit()
        responses = await asyncio.gather(
            *(self._read_feed(feed.url) for feed in feeds), return_exceptions=True
        )
        observed_at = datetime.now(UTC)
        observed = failures = 0
        poll_interval = timedelta(seconds=settings.NEWS_INTAKE_POLL_SECONDS)
        for feed, response in zip(feeds, responses):
            scheduled_at = feed.next_poll_at or now
            # Advance from the scheduled check. A download may finish after
            # the scheduler's anchor and otherwise make it skip the next tick.
            elapsed_intervals = (now - scheduled_at) // poll_interval
            feed.next_poll_at = scheduled_at + (elapsed_intervals + 1) * poll_interval
            feed.last_checked_at = datetime.now(UTC)
            feed.lease_until = None
            if isinstance(response, Exception):
                failures += 1
                feed.last_status = "error"
                feed.last_error = f"{type(response).__name__}: {str(response)[:300]}"
                feed.new_count = 0
            else:
                feed.new_count = await self._record(
                    feed, response, observed_at=observed_at
                )
                observed += feed.new_count
                feed.entry_count = len(response)
                feed.last_status = "ok"
                feed.last_error = None
                feed.last_success_at = feed.last_checked_at
            await self.session.commit()
        # Current reports' item codes decide how soon they are read.
        classified = await record_edgar_items(self.session)
        return {
            "status": "warning" if failures else "ok" if feeds else "idle",
            "feeds_checked": len(feeds),
            "feeds_failed": failures,
            "new_observations": observed,
            "current_reports_classified": classified,
        }

    @staticmethod
    async def _read_feed(url):
        text = await fetch_public_text(url, timeout_seconds=12, max_bytes=524288)
        return await asyncio.to_thread(parse_feed, text)

    async def _record(self, feed, rows, *, observed_at=None):
        payloads = []
        now = observed_at or datetime.now(UTC)
        earliest = now - timedelta(hours=settings.NEWS_INTAKE_LOOKBACK_HOURS)
        request_id = str(uuid4())
        for item in rows:
            published = parse_publication_datetime(item.get("published_date"))
            updated = parse_publication_datetime(item.get("updated_date"))
            time_basis = _feed_time_basis(
                published, updated, earliest=earliest, latest=now
            )
            outcome = "observed"
            if published is None and updated is None:
                outcome = "publication_unverified"
            elif time_basis is None:
                outcome = (
                    "publication_outside_window"
                    if published
                    else "feed_update_outside_window"
                )
            version = hashlib.sha256(
                json.dumps(
                    {
                        k: item.get(k)
                        for k in (
                            "title",
                            "url",
                            "content",
                            "published_date",
                            "updated_date",
                        )
                    },
                    sort_keys=True,
                ).encode()
            ).hexdigest()
            observation_id = uuid5(feed.id, version)
            payloads.append(
                dict(
                    id=observation_id,
                    provider=FEED_PROVIDER,
                    request_id=request_id,
                    query=feed.url,
                    effective_query=feed.url,
                    search_title=f"Publisher feed: {feed.name}",
                    result_rank=item["feed_rank"],
                    result_title=item["title"],
                    url=item["url"],
                    snippet=item["content"],
                    content_kind="feed_summary",
                    outcome=outcome,
                    subject_type="portfolio",
                    subject_name="Portfolio",
                    observed_at=now,
                    metadata_json={
                        "feed_id": str(feed.id),
                        "content_hash": version,
                        "published_date": item.get("published_date"),
                        "updated_date": item.get("updated_date"),
                        **(
                            {"batch_updated_date": item["batch_updated_date"]}
                            if item.get("batch_updated_date")
                            else {}
                        ),
                        "publication_basis": (
                            "publisher_feed_metadata" if published else None
                        ),
                        "intake_time_basis": (
                            "publisher_feed_updated"
                            if time_basis == "publisher_feed_updated"
                            else None
                        ),
                        "fetch_attempts": 0,
                    },
                )
            )
        if not payloads:
            return 0
        updated_candidates = [
            row["id"]
            for row in payloads
            if row["metadata_json"]["intake_time_basis"] == "publisher_feed_updated"
        ]
        if updated_candidates:
            await self.session.execute(
                update(ResearchDiscoveryObservation)
                .where(
                    ResearchDiscoveryObservation.id.in_(updated_candidates),
                    ResearchDiscoveryObservation.outcome.in_(
                        ("publication_unverified", "publication_outside_window")
                    ),
                )
                .values(
                    outcome="observed",
                    metadata_json=ResearchDiscoveryObservation.metadata_json.op("||")(
                        cast({"intake_time_basis": "publisher_feed_updated"}, JSONB)
                    ),
                )
            )
        created = (
            await self.session.execute(
                insert(ResearchDiscoveryObservation)
                .values(payloads)
                .on_conflict_do_nothing(
                    index_elements=[ResearchDiscoveryObservation.id]
                )
                .returning(
                    ResearchDiscoveryObservation.id, ResearchDiscoveryObservation.url
                )
            )
        ).all()
        if created:
            # A changed headline is new availability, not a backdated claim.
            # Both insertion and supersession are bounded batch operations.
            await self.session.execute(
                update(ResearchDiscoveryObservation)
                .where(
                    ResearchDiscoveryObservation.provider == FEED_PROVIDER,
                    ResearchDiscoveryObservation.query == feed.url,
                    ResearchDiscoveryObservation.url.in_([row.url for row in created]),
                    ResearchDiscoveryObservation.id.not_in([row.id for row in created]),
                    ResearchDiscoveryObservation.outcome.in_(
                        ["observed", "fetch_failed"]
                    ),
                )
                .values(outcome="superseded_by_feed_update")
            )
        return len(created)

    @staticmethod
    def _capture_scope(now):
        observation = ResearchDiscoveryObservation
        return (
            observation.provider == FEED_PROVIDER,
            observation.metadata_json["feed_id"].astext.in_(
                select(cast(PublisherFeed.id, String)).where(
                    PublisherFeed.enabled.is_(True)
                )
            ),
            observation.observed_at
            >= now - timedelta(hours=settings.NEWS_INTAKE_LOOKBACK_HOURS),
        )

    async def capture_pending(self):
        now = datetime.now(UTC)
        stamp = now.isoformat()
        oldest_observation = now - timedelta(hours=settings.NEWS_INTAKE_LOOKBACK_HOURS)
        await self.session.execute(
            update(ResearchDiscoveryObservation)
            .where(
                ResearchDiscoveryObservation.provider == FEED_PROVIDER,
                ResearchDiscoveryObservation.outcome == "fetching",
                ResearchDiscoveryObservation.metadata_json["fetch_lease_until"].astext
                < stamp,
            )
            .values(outcome="observed")
        )
        eligible = [
            *self._capture_scope(now),
            ResearchDiscoveryObservation.outcome.in_(["observed", "fetch_failed"]),
            or_(
                ResearchDiscoveryObservation.metadata_json["next_fetch_at"].astext.is_(
                    None
                ),
                ResearchDiscoveryObservation.metadata_json["next_fetch_at"].astext
                <= stamp,
            ),
        ]
        linked_before_fetch = await self._link_captured_versions(eligible, stamp)
        batch = settings.NEWS_INTAKE_FETCH_BATCH_SIZE
        base = select(ResearchDiscoveryObservation).where(*eligible)
        captured = aliased(ResearchDiscoveryObservation)
        already_captured = (
            select(captured.id)
            .where(
                captured.provider == FEED_PROVIDER,
                captured.url == ResearchDiscoveryObservation.url,
                captured.evidence_id.is_not(None),
                captured.observed_at >= oldest_observation,
            )
            .exists()
        )
        # Separate subscriptions on the same host share editorial capacity.
        # Prioritize current disclosures within EDGAR's shared host allocation.
        # Prioritize first captures without letting one publisher fill the batch.
        editorial_order = (
            already_captured,
            is_edgar_current_report(
                ResearchDiscoveryObservation.url,
                ResearchDiscoveryObservation.result_title,
            ).desc(),
            ResearchDiscoveryObservation.result_rank,
            ResearchDiscoveryObservation.observed_at.desc(),
            ResearchDiscoveryObservation.id,
        )
        publisher_queue = base.with_only_columns(
            ResearchDiscoveryObservation.id,
            already_captured.label("already_captured"),
            _publisher_position(editorial_order).label("publisher_position"),
        ).subquery()
        priority = (
            list(
                await self.session.scalars(
                    select(ResearchDiscoveryObservation)
                    .join(
                        publisher_queue,
                        publisher_queue.c.id == ResearchDiscoveryObservation.id,
                    )
                    .where(*eligible)
                    .order_by(
                        publisher_queue.c.already_captured,
                        publisher_queue.c.publisher_position,
                        ResearchDiscoveryObservation.result_rank,
                        ResearchDiscoveryObservation.observed_at.desc(),
                        ResearchDiscoveryObservation.id,
                    )
                    .limit(max(0, batch - 1))
                    .with_for_update(skip_locked=True, of=ResearchDiscoveryObservation)
                )
            )
            if batch > 1
            else []
        )
        observation = ResearchDiscoveryObservation
        publisher_host = _publisher_host(observation)
        backlog_claim = observation.metadata_json["backlog_claimed_at"].astext
        last_backlog_claim = (
            select(
                publisher_host.label("host"),
                func.max(backlog_claim).label("claimed_at"),
            )
            .where(
                observation.provider == FEED_PROVIDER,
                observation.observed_at >= oldest_observation,
                backlog_claim.is_not(None),
            )
            .group_by("host")
            .subquery()
        )
        # Give each publisher's oldest due lead a turn through the backlog slot.
        backlog = list(
            await self.session.scalars(
                base.outerjoin(
                    last_backlog_claim,
                    last_backlog_claim.c.host == publisher_host,
                )
                .where(observation.id.not_in([row.id for row in priority]))
                .order_by(
                    last_backlog_claim.c.claimed_at.asc().nullsfirst(),
                    observation.observed_at,
                    observation.id,
                )
                .limit(batch - len(priority))
                .with_for_update(skip_locked=True, of=observation)
            )
        )
        selected = priority + backlog
        backlog_ids = {row.id for row in backlog}
        tokens = {row.id: str(uuid4()) for row in selected}
        for row in selected:
            row.outcome = "fetching"
            row.metadata_json = {
                **(row.metadata_json or {}),
                "fetch_token": tokens[row.id],
                "fetch_lease_until": (now + timedelta(minutes=3)).isoformat(),
                **({"backlog_claimed_at": stamp} if row.id in backlog_ids else {}),
            }
        await self.session.commit()
        ingestion = IngestionService(self.session)
        # Ingestion commits the raw receipt before linking it to discovery. A
        # crash in that gap must reconcile the existing receipt, not ingest twice.
        existing_rows = (
            list(
                await self.session.scalars(
                    select(RawEvidence).where(
                        RawEvidence.metadata_json[
                            "discovery_observation_id"
                        ].astext.in_([str(row.id) for row in selected])
                    )
                )
            )
            if selected
            else []
        )
        existing_by_observation = {
            (row.metadata_json or {}).get("discovery_observation_id"): row
            for row in existing_rows
        }
        versions = {_entry_version(row) for row in selected}
        existing_by_version = await self._captured_versions(versions)
        for row in selected:
            recovered_receipt = existing_by_observation.get(str(row.id))
            if recovered_receipt is not None:
                existing_by_version.setdefault(_entry_version(row), recovered_receipt)
        pending_network = dict.fromkeys(
            _entry_version(row)
            for row in selected
            if str(row.id) not in existing_by_observation
            and _entry_version(row) not in existing_by_version
        )
        network_results = await asyncio.gather(
            *(ingestion.fetch_url_document(url) for url, _version in pending_network),
            return_exceptions=True,
        )
        results_by_version = dict(zip(pending_network, network_results))
        fetched = failed = recovered = reused = 0
        for selected_row in selected:
            row = await self.session.scalar(
                select(ResearchDiscoveryObservation)
                .where(
                    ResearchDiscoveryObservation.id == selected_row.id,
                    ResearchDiscoveryObservation.outcome == "fetching",
                    ResearchDiscoveryObservation.metadata_json["fetch_token"].astext
                    == tokens[selected_row.id],
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if row is None:
                continue
            version = _entry_version(row)
            existing = existing_by_observation.get(str(row.id))
            matched_version = (
                existing_by_version.get(version) if existing is None else None
            )
            metadata = dict(row.metadata_json or {})
            metadata.pop("fetch_lease_until", None)
            metadata.pop("fetch_token", None)
            result = (
                results_by_version.get(version)
                if existing is None and matched_version is None
                else None
            )
            if result is not None:
                attempts = int(metadata.get("fetch_attempts") or 0) + 1
                metadata["fetch_attempts"] = attempts
            if matched_version is not None:
                existing = matched_version
                metadata["reused_receipt"] = True
                metadata["linked_at"] = datetime.now(UTC).isoformat()
                canonical_url = (existing.metadata_json or {}).get(
                    "canonical_source_url"
                )
                if canonical_url:
                    metadata["canonical_source_url"] = canonical_url
                reused += 1
            if isinstance(result, FetchedUrlDocument):
                metadata.update(
                    canonical_source_url=result.canonical_url,
                    fetched_at=datetime.now(UTC).isoformat(),
                )
                existing = await self._matching_document_receipt(result)
                if existing is not None:
                    metadata["reused_receipt"] = True
                    reused += 1
            if existing is not None:
                row.evidence_id = existing.id
                row.outcome = "ingested_evidence"
                row.error = None
                metadata.pop("next_fetch_at", None)
                existing_by_version[version] = existing
                if str(row.id) in existing_by_observation:
                    metadata["recovered_receipt"] = True
                    recovered += 1
            elif isinstance(result, Exception):
                failed += 1
                row.error = f"{type(result).__name__}: {str(result)[:300]}"
                if (
                    isinstance(result, UrlFetchNetworkError)
                    and result.status_code == HTTPStatus.UNAUTHORIZED
                ):
                    row.outcome = "fetch_access_required"
                    metadata.pop("next_fetch_at", None)
                elif isinstance(result, UploadTooLargeError):
                    row.outcome = "fetch_size_limit"
                    metadata.pop("next_fetch_at", None)
                elif (
                    isinstance(result, SourceContentUnavailable)
                    and not result.retryable
                ):
                    row.outcome = "fetch_content_unavailable"
                    metadata.pop("next_fetch_at", None)
                elif attempts < 3:
                    row.outcome = "fetch_failed"
                    metadata["next_fetch_at"] = (
                        datetime.now(UTC) + timedelta(minutes=15 * attempts)
                    ).isoformat()
                else:
                    row.outcome = "fetch_retry_exhausted"
                    metadata.pop("next_fetch_at", None)
            else:
                source = await SourceLearningService(
                    self.session
                ).get_or_create_source_for_url(
                    url=row.url,
                    title=row.result_title,
                    preferred_type="news",
                    description="Auto-discovered through a publisher feed; not an operator trust decision.",
                )
                evidence = await ingestion.ingest_text(
                    RawEvidenceCreate(
                        title=row.result_title,
                        source_id=source.source.id,
                        source_item_type=result.source_item_type or "news",
                        url=row.url,
                        public_time=result.public_time,
                        content=result.content,
                        metadata_json={
                            **result.capture_metadata,
                            "trigger": "publisher_feed_intake",
                            "discovery_observation_id": str(row.id),
                            "feed_id": metadata["feed_id"],
                            "feed_published_date": metadata.get("published_date"),
                            "feed_updated_date": metadata.get("updated_date"),
                            "discovered_at": row.observed_at.isoformat(),
                            "fetched_at": metadata["fetched_at"],
                            "content_origin": "direct_page",
                            "canonical_source_url": result.canonical_url,
                            "publication_time_source": (
                                "document_metadata" if result.public_time else None
                            ),
                        },
                    ),
                    process_now=False,
                    fetched_document=True,
                )
                row.evidence_id = evidence.id
                row.outcome = "ingested_evidence"
                row.error = None
                existing_by_version[version] = evidence
                fetched += 1
            row.metadata_json = metadata
            await self.session.commit()
        return {
            "articles_selected": len(selected) + linked_before_fetch,
            "articles_fetched": fetched,
            "articles_failed": failed,
            "articles_recovered": recovered,
            "articles_reused": reused + linked_before_fetch,
        }

    @staticmethod
    def _usable_capture_receipts(observation):
        return (
            select(observation, RawEvidence)
            .join(RawEvidence, observation.evidence_id == RawEvidence.id)
            .where(
                observation.provider == FEED_PROVIDER,
                RawEvidence.raw_content_ref.is_not(None),
                RawEvidence.metadata_json["storage_missing"].as_boolean().is_not(True),
            )
            .order_by(observation.observed_at, observation.id)
        )

    async def _link_captured_versions(self, eligible, stamp):
        """Resolve already retained versions before reserving download slots."""
        observation = ResearchDiscoveryObservation
        captured = aliased(observation)
        receipt = (
            self._usable_capture_receipts(captured)
            .with_only_columns(
                RawEvidence.id.label("evidence_id"),
                RawEvidence.metadata_json["canonical_source_url"].astext.label(
                    "canonical_url"
                ),
                maintain_column_froms=True,
            )
            .where(
                captured.url == observation.url,
                captured.metadata_json["content_hash"].astext
                == observation.metadata_json["content_hash"].astext,
            )
            .correlate(observation)
            .limit(1)
            .lateral()
        )
        links = (
            select(observation.id, receipt.c.evidence_id, receipt.c.canonical_url)
            .select_from(observation)
            .join(receipt, true())
            .where(*eligible)
            .with_for_update(skip_locked=True, of=observation)
            .cte("captured_links")
        )
        metadata = (
            observation.metadata_json.op("-")("fetch_token")
            .op("-")("fetch_lease_until")
            .op("-")("next_fetch_at")
            .op("||")(cast({"reused_receipt": True, "linked_at": stamp}, JSONB))
            .op("||")(
                func.jsonb_strip_nulls(
                    func.jsonb_build_object(
                        cast("canonical_source_url", String), links.c.canonical_url
                    )
                )
            )
        )
        linked = await self.session.scalars(
            update(observation)
            .where(observation.id == links.c.id)
            .values(
                evidence_id=links.c.evidence_id,
                outcome="ingested_evidence",
                error=None,
                metadata_json=metadata,
            )
            .returning(observation.id)
        )
        return len(linked.all())

    async def _captured_versions(self, versions):
        if not versions:
            return {}
        observation = ResearchDiscoveryObservation
        rows = (
            await self.session.execute(
                self._usable_capture_receipts(observation).where(
                    tuple_(
                        observation.url,
                        observation.metadata_json["content_hash"].astext,
                    ).in_(sorted(versions)),
                )
            )
        ).all()
        receipts = {}
        for observation, evidence in rows:
            receipts.setdefault(_entry_version(observation), evidence)
        return receipts

    async def _matching_document_receipt(
        self, document: FetchedUrlDocument
    ) -> RawEvidence | None:
        content_hash = hashlib.sha256(document.content.encode("utf-8")).hexdigest()
        # Different feed-entry leases can resolve to the same document concurrently.
        await self.session.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended(f"publisher-document:{content_hash}", 0)
                )
            )
        )
        matches = await self.session.scalars(
            select(RawEvidence)
            .where(
                RawEvidence.content_hash == content_hash,
                RawEvidence.public_time.is_not_distinct_from(document.public_time),
                RawEvidence.raw_content_ref.is_not(None),
                RawEvidence.metadata_json["storage_missing"].as_boolean().is_not(True),
                RawEvidence.metadata_json["trigger"].astext == "publisher_feed_intake",
                RawEvidence.metadata_json["canonical_source_url"].astext
                == document.canonical_url,
            )
            .order_by(RawEvidence.created_at, RawEvidence.id)
        )
        origin = urlsplit(document.url).netloc.casefold()
        return next(
            (
                row
                for row in matches
                if urlsplit(row.url or "").netloc.casefold() == origin
            ),
            None,
        )

    async def recent_context(self, *, window_hours=24, as_of=None):
        """Expose original passages and recently checked provisional discoveries."""
        now = as_of or datetime.now(UTC)
        earliest = now - timedelta(hours=window_hours)
        fresh_since = now - timedelta(seconds=settings.NEWS_INTAKE_POLL_SECONDS * 2)
        feeds = list(
            await self.session.scalars(
                select(PublisherFeed)
                .where(PublisherFeed.enabled.is_(True))
                .order_by(PublisherFeed.name, PublisherFeed.url)
            )
        )
        fresh = [
            f
            for f in feeds
            if settings.NEWS_INTAKE_ENABLED
            and f.last_status == "ok"
            and f.last_success_at
            and fresh_since <= f.last_success_at <= now
        ]
        rows = []
        if fresh:
            observation = ResearchDiscoveryObservation
            editorial_order = (
                observation.result_rank,
                observation.observed_at.desc(),
                observation.id,
            )
            latest_version = (
                select(
                    observation.id,
                    func.row_number()
                    .over(
                        partition_by=observation.url,
                        order_by=(observation.observed_at.desc(), observation.id),
                    )
                    .label("version_rank"),
                )
                .where(
                    observation.provider == FEED_PROVIDER,
                    observation.metadata_json["feed_id"].astext.in_(
                        [str(f.id) for f in fresh]
                    ),
                    observation.observed_at.between(earliest, now),
                    observation.outcome.not_in(NON_CURRENT_FEED_OUTCOMES),
                )
                .subquery()
            )
            # Versions of the same story should not each take a publisher slot.
            rows = list(
                await self.session.scalars(
                    select(observation)
                    .join(latest_version, latest_version.c.id == observation.id)
                    .where(latest_version.c.version_rank == 1)
                    .order_by(_publisher_position(editorial_order), *editorial_order)
                    .limit(200)
                )
            )
        releases = (
            await government_release_context(
                self.session, now, limit=RECENT_CONTEXT_LIMIT
            )
            if settings.NEWS_INTAKE_ENABLED
            else []
        )
        release_urls = {release["url"] for release in releases}
        results = []
        for row in rows:
            if row.url in release_urls:
                continue
            metadata = row.metadata_json or {}
            time_basis = _feed_time_basis(
                parse_publication_datetime(metadata.get("published_date")),
                parse_publication_datetime(metadata.get("updated_date")),
                earliest=earliest,
                latest=now,
            )
            if time_basis is None:
                continue
            results.append(
                {
                    "title": row.result_title,
                    "url": row.url,
                    "content": row.snippet,
                    "published_date": metadata.get("published_date"),
                    "updated_date": metadata.get("updated_date"),
                    "time_basis": time_basis,
                    "observed_at": row.observed_at.isoformat(),
                    "evidence_id": str(row.evidence_id) if row.evidence_id else None,
                    "content_kind": "feed_summary",
                    "lane": "Publisher news",
                    "score": None,
                    "feed_rank": row.result_rank,
                }
            )
            if len(results) == RECENT_CONTEXT_LIMIT:
                break
        if not settings.NEWS_INTAKE_ENABLED:
            status = "intake_disabled"
        elif not fresh:
            status = "no_fresh_feed_checks"
        else:
            status = "provisional" if results else "no_recent_results"
        checks = [
            {
                "lane": "Publisher news",
                "query": "; ".join(dict.fromkeys(f.name for f in fresh))
                or "Publisher feeds",
                "status": status,
                "result_count": len(results),
                "window_hours": window_hours,
                "coverage": "bounded_publisher_feeds_not_exhaustive",
                "fresh_feeds": len(fresh),
                "enabled_feeds": len(feeds),
            }
        ]
        if releases:
            checks.append(
                {
                    "lane": "Stored government releases",
                    "query": "Original publisher passages retained by Prophet",
                    "status": "retained",
                    "result_count": len(releases),
                    "window_hours": settings.NEWS_INTAKE_LOOKBACK_HOURS,
                    "coverage": "stored_evidence_not_current_search",
                    "fresh_feeds": 0,
                    "enabled_feeds": len(feeds),
                }
            )
        return {"results": releases + results, "checks": checks}

    async def status(self, *, offset=0, current_only=False, query=""):
        now = datetime.now(UTC)
        feeds = list(
            await self.session.scalars(
                select(PublisherFeed).order_by(PublisherFeed.name, PublisherFeed.id)
            )
        )
        pending = ResearchDiscoveryObservation.outcome.in_(
            ["observed", "fetching", "fetch_failed"]
        )
        count, oldest = (
            await self.session.execute(
                select(
                    func.count(), func.min(ResearchDiscoveryObservation.observed_at)
                ).where(*self._capture_scope(now), pending)
            )
        ).one()
        observation = ResearchDiscoveryObservation
        publisher_scope = observation.provider == FEED_PROVIDER
        filters = (
            [
                *self._capture_scope(now),
                observation.outcome.not_in(NON_CURRENT_FEED_OUTCOMES),
            ]
            if current_only
            else [publisher_scope]
        )
        query = query.strip()
        if query:
            filters.append(
                or_(
                    observation.result_title.icontains(query, autoescape=True),
                    observation.url.icontains(query, autoescape=True),
                    observation.query.icontains(query, autoescape=True),
                    observation.search_title.icontains(query, autoescape=True),
                )
            )
        rows = (
            await self.session.execute(
                select(
                    observation,
                    RawEvidence.ingest_time,
                    EvidenceProcessingState.extraction_status,
                    EvidenceProcessingState.extraction_completed_at,
                    EvidenceProcessingState.source_text_state_json[
                        "next_offset"
                    ].as_integer(),
                    EvidenceProcessingState.source_text_state_json[
                        "document_chars"
                    ].as_integer(),
                )
                .outerjoin(RawEvidence, RawEvidence.id == observation.evidence_id)
                .outerjoin(
                    EvidenceProcessingState,
                    EvidenceProcessingState.raw_evidence_id == observation.evidence_id,
                )
                .where(*filters)
                .order_by(
                    observation.observed_at.desc(),
                    observation.result_rank,
                    observation.id.desc(),
                )
                .offset(offset)
                .limit(20)
            )
        ).all()
        count_observations = select(func.count()).select_from(observation)
        total = await self.session.scalar(count_observations.where(publisher_scope))
        match_count = (
            await self.session.scalar(count_observations.where(*filters))
            if query
            else None
        )
        return {
            "enabled": settings.NEWS_INTAKE_ENABLED,
            "pending_count": count,
            "oldest_pending_at": oldest,
            "poll_seconds": settings.NEWS_INTAKE_POLL_SECONDS,
            "capture_seconds": settings.NEWS_INTAKE_CAPTURE_SECONDS,
            "fetch_batch_size": settings.NEWS_INTAKE_FETCH_BATCH_SIZE,
            "lookback_hours": settings.NEWS_INTAKE_LOOKBACK_HOURS,
            "feeds": [
                {
                    "id": f.id,
                    "name": f.name,
                    "url": f.url,
                    "enabled": f.enabled,
                    "last_checked_at": f.last_checked_at,
                    "last_success_at": f.last_success_at,
                    "status": f.last_status,
                    "error": f.last_error,
                    "entry_count": f.entry_count,
                    "new_count": f.new_count,
                    "next_poll_at": f.next_poll_at,
                }
                for f in feeds
            ],
            "total": total,
            "match_count": match_count,
            "query": query,
            "current_only": current_only,
            "offset": offset,
            "items": [
                {
                    "id": r.id,
                    "title": r.result_title,
                    "url": r.url,
                    "feed_url": r.query,
                    "published_date": (r.metadata_json or {}).get("published_date"),
                    "updated_date": (r.metadata_json or {}).get("updated_date"),
                    "observed_at": r.observed_at,
                    "outcome": r.outcome,
                    "error": r.error,
                    "evidence_id": r.evidence_id,
                    "fetched_at": (r.metadata_json or {}).get("fetched_at"),
                    "linked_at": (r.metadata_json or {}).get("linked_at"),
                    "evidence_saved_at": evidence_saved_at,
                    "extraction_status": extraction_status,
                    "extracted_at": extracted_at,
                    "text_submitted_chars": submitted_chars,
                    "text_total_chars": document_chars,
                }
                for r, evidence_saved_at, extraction_status, extracted_at, submitted_chars, document_chars in rows
            ],
        }
