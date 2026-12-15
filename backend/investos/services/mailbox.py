from __future__ import annotations

import asyncio
import email
import imaplib
import json
import logging
import re
import ssl
import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.header import decode_header, make_header
from email.message import Message
from typing import Any, NamedTuple
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from investos.core.dates import parse_iso_datetime
from investos.core.imap_utils import build_imap_search_query
from investos.core.llm import LLMProviderCooldownError, call_llm_json
from investos.core.prompting import bounded_document_excerpt
from investos.core.providers import StructuredGenerationError
from investos.models.evidence import RawEvidence
from investos.models.mailbox import MailboxReceiptIdentity
from investos.models.portfolio import Transaction
from investos.models.review import ReviewQueueItem
from investos.models.source import Source
from investos.schemas.integrations import (
    GmailIntegrationTestRequest,
    GmailIntegrationTestResponse,
)
from investos.schemas.portfolio import TransactionCreate
from investos.services.ingestion import IngestionService
from investos.services.mailbox_identity import MailboxIdentityService, MailboxScope
from investos.services.portfolio import (
    MailboxTransactionReconciliationRequired,
    PortfolioService,
)
from investos.services.receipt_attention import ReceiptAttentionService
from investos.services.runtime_settings import RuntimeSettingsStore

logger = logging.getLogger(__name__)


def more_mail_to_read(result: dict[str, Any]) -> bool:
    """A scan stopped at its budget with nothing failing or waiting for a
    model, so the next batch can be read straight away. A failure or a wait
    is left to the next scheduled check rather than retried in a loop."""
    return (
        int(result.get("remaining_messages") or 0) > 0
        and not int(result.get("failed_messages") or 0)
        and not int(result.get("deferred_messages") or 0)
    )


ORDER_CONFIRMATION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "document_type": {
            "type": "string",
            "enum": [
                "order_confirmation",
                "dividend_notice",
                "cash_activity",
                "corporate_action",
                "account_transfer",
                "newsletter",
                "other",
            ],
        },
        "confidence": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
            "description": "Score from 0.0 to 1.0",
        },
        "ticker": {"type": "string"},
        "action": {"type": "string"},
        "quantity": {"type": "number"},
        "price": {"type": "number"},
        "executed_at": {"type": "string"},
        "notes": {"type": "string"},
        "source_item_type": {"type": "string"},
    },
    "required": [
        "document_type",
        "confidence",
        "ticker",
        "action",
        "quantity",
        "price",
        "executed_at",
        "notes",
        "source_item_type",
    ],
}

GMAIL_OPERATIONAL_SOURCE_NAME = "Gmail Operational Inbox"
RECONCILIATION_DOCUMENT_TYPES = {"account_transfer"}
RECONCILIATION_CORPORATE_ACTIONS = {"merger", "spinoff", "exercise", "assign", "expire"}


# RFC 2177: a client should end IDLE and issue it again at least every 29
# minutes, or the server may log it off as inactive.
IDLE_RENEW_SECONDS = 29 * 60
_IDLE_TAG = b"PIDLE"


class MailWatch(NamedTuple):
    """One IDLE session on the receipts folder."""

    # The folder's next UID when the session began and when it ended. A
    # difference between one session's end and the next one's start is mail
    # that arrived while no session was open.
    began_at_uid: str | None
    ended_at_uid: str | None
    arrived: bool


def _next_uid(mailbox: imaplib.IMAP4) -> str | None:
    _, data = mailbox.response("UIDNEXT")
    if data and isinstance(data[0], bytes):
        return data[0].decode("ascii")
    return None


def _closed(phase: str, last: bytes) -> ConnectionError:
    """The server closed the session; say when, and what it said last."""
    said = last.decode("ascii", "replace").strip()[:120]
    return ConnectionError(f"imap_connection_closed {phase} (last: {said!r})")


def idle_for_mail(
    runtime,
    *,
    renew_seconds: float = IDLE_RENEW_SECONDS,
    on_idle: Callable[[], None] | None = None,
):
    """Wait on the receipts folder until the server announces new mail or the
    IDLE period ends (RFC 2177). Returns None when the server has no IDLE.
    `on_idle` is called once the server has accepted IDLE.

    Blocking; run it in a thread."""
    mailbox = imaplib.IMAP4_SSL(
        runtime.imap_host,
        runtime.imap_port,
        ssl_context=ssl.create_default_context(),
        timeout=30,
    )
    try:
        mailbox.login(runtime.username, runtime.password)
        status, _ = mailbox.select(runtime.folder, readonly=True)
        if status != "OK":
            raise RuntimeError("gmail_folder_unavailable")
        began = _next_uid(mailbox)
        status, capabilities = mailbox.capability()
        if status != "OK" or b"IDLE" not in b" ".join(capabilities).upper().split():
            return None
        mailbox.send(_IDLE_TAG + b" IDLE\r\n")
        arrived = False
        last = b""
        while True:
            line = mailbox.readline()
            if not line:
                raise _closed("before IDLE began", last)
            last = line
            if line.startswith(b"+"):
                break
            if line.startswith(_IDLE_TAG):
                raise RuntimeError("imap_idle_refused")
            arrived = arrived or line.rstrip().upper().endswith(b" EXISTS")
        if on_idle is not None:
            on_idle()
        deadline = time.monotonic() + renew_seconds
        try:
            while not arrived and (remaining := deadline - time.monotonic()) > 0:
                mailbox.socket().settimeout(remaining)
                line = mailbox.readline()
                if not line:
                    raise _closed("during IDLE", last)
                last = line
                arrived = line.rstrip().upper().endswith(b" EXISTS")
        except TimeoutError:
            # Nothing arrived this period. A socket that timed out cannot be
            # read again, so this session closes and the next one logs in.
            return MailWatch(began, began, False)
        mailbox.socket().settimeout(30)
        mailbox.send(b"DONE\r\n")
        while not (line := mailbox.readline()).startswith(_IDLE_TAG):
            if not line:
                raise _closed("after DONE", last)
            last = line
        status, _ = mailbox.select(runtime.folder, readonly=True)
        ended = _next_uid(mailbox) if status == "OK" else None
        mailbox.logout()
        return MailWatch(began, ended, arrived)
    finally:
        try:
            mailbox.shutdown()
        except OSError:
            pass


async def watch_for_mail(
    on_new_mail: Callable[[], None], on_watching: Callable[[bool], None]
) -> None:
    """Hold an IDLE session on the receipts folder and wake the mail sync when
    mail arrives. The sync's own interval still runs, as the fallback.

    `on_watching(True)` is called from the session's thread when the server
    accepts IDLE, so it happens before the session's end is handled here; it
    must only record state."""
    from investos.services.runtime_settings import RuntimeSettingsStore

    last_uid: str | None = None
    failures = 0
    reported: str | None = None
    while True:
        runtime = RuntimeSettingsStore.load().gmail
        if not (runtime.enabled and runtime.username and runtime.password):
            on_watching(False)
            return
        try:
            watch = await asyncio.to_thread(
                idle_for_mail,
                runtime,
                on_idle=lambda: on_watching(True),
            )
        except (OSError, EOFError, RuntimeError, imaplib.IMAP4.error) as exc:
            on_watching(False)
            failures += 1
            # Each new reason is logged once; a repeat of it is not.
            if str(exc) != reported:
                reported = str(exc)
                logger.warning("Mail watch interrupted: %s", exc)
            # Back off from 15 seconds up to one IDLE period, so a refused
            # login is not retried in a tight loop.
            await asyncio.sleep(min(15 * 2 ** (failures - 1), IDLE_RENEW_SECONDS))
            continue
        if watch is None:
            logger.info("The mail server has no IDLE; mail is read on its interval.")
            on_watching(False)
            return
        failures = 0
        reported = None
        on_watching(True)
        missed = last_uid is not None and watch.began_at_uid != last_uid
        last_uid = watch.ended_at_uid
        if watch.arrived or missed:
            on_new_mail()


class GmailMailboxService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.ingestion = IngestionService(session)
        self.portfolio = PortfolioService(session)
        self.identities = MailboxIdentityService(session, self)

    async def sync_recent_messages(self, limit: int | None = None) -> dict[str, Any]:
        runtime = RuntimeSettingsStore.load().gmail
        issue = self._configuration_issue(
            runtime, require_enabled=True, require_scope=True
        )
        if issue:
            return {
                "status": issue,
                "processed_messages": 0,
                "transactions_created": 0,
                "skipped_existing": 0,
                "skipped_irrelevant": 0,
                "detail": issue,
            }
        # Read/unread is a user's mailbox state, not an import checkpoint.
        # Receipt identity and ledger completion determine outstanding work.
        return await self._run_mailbox_scan(
            runtime=runtime,
            search_mode="ALL",
            limit=runtime.fetch_limit if limit is None else limit,
        )

    async def _run_mailbox_scan(
        self,
        *,
        runtime,
        search_mode: str,
        limit: int,
    ) -> dict[str, Any]:
        # Session-level lock survives the per-receipt commits and is shared by
        # manual backfills and scheduler processes. Closing the connection also
        # releases it if this process exits unexpectedly.
        from investos.db import engine

        async with engine.connect() as connection:
            acquired = await connection.scalar(
                text("SELECT pg_try_advisory_lock(hashtext('prophet:mailbox-import'))")
            )
            if not acquired:
                return {
                    "status": "busy",
                    "detail": "A mailbox import is already running.",
                }
            try:
                return await self._scan_mailbox(
                    runtime=runtime, search_mode=search_mode, limit=limit
                )
            finally:
                await connection.execute(
                    text(
                        "SELECT pg_advisory_unlock(hashtext('prophet:mailbox-import'))"
                    )
                )

    async def _scan_mailbox(
        self, *, runtime, search_mode: str, limit: int
    ) -> dict[str, Any]:
        if limit < 1:
            raise ValueError("Mailbox scan limit must be positive.")
        processed = 0
        transactions_created = 0
        skipped_existing = 0
        skipped_irrelevant = 0
        failed_messages = 0
        review_messages = 0
        deferred_messages = 0
        model_available = True

        mailbox = await asyncio.to_thread(
            imaplib.IMAP4_SSL,
            runtime.imap_host,
            runtime.imap_port,
            ssl_context=ssl.create_default_context(),
            timeout=30,
        )
        try:
            await asyncio.to_thread(mailbox.login, runtime.username, runtime.password)

            actual_folder = runtime.folder
            status, _ = await asyncio.to_thread(
                mailbox.select, actual_folder, readonly=True
            )
            if status != "OK":
                raise RuntimeError("gmail_folder_unavailable")

            _, validity_data = await asyncio.to_thread(mailbox.response, "UIDVALIDITY")
            if not validity_data or not isinstance(validity_data[0], bytes):
                raise RuntimeError("gmail_mailbox_identity_unavailable")
            identity = MailboxScope.from_runtime(
                runtime, validity_data[0].decode("ascii")
            )
            capability_status, capability_data = await asyncio.to_thread(
                mailbox.capability
            )
            if capability_status != "OK":
                raise RuntimeError("gmail_capabilities_unavailable")
            gmail_ids = b"X-GM-EXT-1" in b" ".join(capability_data).upper().split()
            if (
                runtime.imap_host.strip().lower()
                in {"imap.gmail.com", "imap.googlemail.com"}
                and not gmail_ids
            ):
                raise RuntimeError("gmail_provider_identity_capability_unavailable")

            search_query = build_imap_search_query(runtime, search_mode)
            logger.info(
                "Mailbox scan: searching folder=%s mode=%s query=%s",
                actual_folder,
                search_mode,
                search_query,
            )

            # Use UID for stable tracking across sessions
            status, data = await asyncio.to_thread(
                mailbox.uid, "SEARCH", None, search_query
            )
            if status != "OK" or not data or data[0] is None:
                raise RuntimeError("gmail_search_failed")
            uids = data[0].split()

            # Apply the budget to outstanding receipts, not the newest N already
            # processed emails. Old gaps then make progress on every catch-up.
            pending_uids = []
            for uid_bytes in uids:
                if await self._already_ingested(uid_bytes.decode("utf-8"), identity):
                    skipped_existing += 1
                else:
                    pending_uids.append(uid_bytes)
            pending_uids = await self._prioritize_pending_uids(pending_uids, identity)
            targeted_uids = pending_uids[:limit]
            remaining_messages = len(pending_uids) - len(targeted_uids)
            logger.info(
                "Mailbox scan: %s matched, %s outstanding being read, %s left for later",
                len(uids),
                len(targeted_uids),
                remaining_messages,
            )

            # Serial book mutations avoid lost updates to cash and shared lots.
            # IMAP UID order is not execution order; replay uses transaction dates.
            batch_size = 1

            from investos.db import async_session_maker

            for i in range(0, len(targeted_uids), batch_size):
                batch = targeted_uids[i : i + batch_size]

                async def _process_uid(uid_bytes):
                    nonlocal processed, transactions_created, skipped_existing, skipped_irrelevant, failed_messages, review_messages, deferred_messages, model_available
                    async with async_session_maker() as session:
                        # Isolate each receipt's transaction and rollback boundary.
                        local_service = GmailMailboxService(session)

                        uid = uid_bytes.decode("utf-8")

                        try:
                            if await local_service._already_ingested(uid, identity):
                                skipped_existing += 1
                                return

                            status, raw_data = await asyncio.to_thread(
                                mailbox.uid,
                                "FETCH",
                                uid,
                                (
                                    "(X-GM-MSGID BODY.PEEK[])"
                                    if gmail_ids
                                    else "(BODY.PEEK[])"
                                ),
                            )
                            if (
                                status != "OK"
                                or not raw_data
                                or not isinstance(raw_data[0], tuple)
                                or not isinstance(raw_data[0][1], bytes)
                            ):
                                raise RuntimeError("gmail_fetch_failed")
                            message = email.message_from_bytes(raw_data[0][1])
                            provider_id = None
                            if gmail_ids:
                                match = re.search(
                                    rb"\bX-GM-MSGID\s+(\d+)\b", raw_data[0][0]
                                )
                                if not match:
                                    raise RuntimeError(
                                        "gmail_provider_message_id_unavailable"
                                    )
                                provider_id = match.group(1).decode("ascii")
                            if not local_service._is_allowed_message(message, runtime):
                                skip_result = await local_service._record_skip(
                                    uid,
                                    message,
                                    identity,
                                    provider_message_id=provider_id,
                                    raw_bytes=raw_data[0][1],
                                )
                                await session.commit()
                                if skip_result.get("needs_reconciliation"):
                                    review_messages += 1
                                elif skip_result.get("skipped_existing"):
                                    skipped_existing += 1
                                else:
                                    skipped_irrelevant += 1
                                return

                            result = await local_service._process_message(
                                uid,
                                message,
                                identity,
                                allow_model=model_available,
                                provider_message_id=provider_id,
                                raw_bytes=raw_data[0][1],
                            )
                            # A deferred receipt is durable retry work, not a
                            # completed classification or posted transaction.
                            await session.commit()
                            if result.get("skipped_existing"):
                                skipped_existing += 1
                                return
                            if result.get("classification_deferred"):
                                deferred_messages += 1
                                if not result.get("answer_unusable"):
                                    model_available = False
                                logger.info("Mailbox receipt %s waits for a model", uid)
                                return
                            if result.get("needs_reconciliation"):
                                review_messages += 1
                            if result.get("skipped_irrelevant"):
                                skipped_irrelevant += 1
                            else:
                                processed += 1
                                if result.get("transaction_created"):
                                    transactions_created += 1
                                    logger.info(
                                        "Mailbox receipt %s added a transaction", uid
                                    )

                        except Exception as exc:
                            failed_messages += 1
                            logger.warning(
                                "Mailbox receipt %s could not be read: %s",
                                uid,
                                type(exc).__name__,
                            )

                # A one-receipt batch keeps book mutations serial.
                await asyncio.gather(*[_process_uid(u) for u in batch])
                if failed_messages:
                    remaining_messages += len(targeted_uids) - i - len(batch)
                    break

                # Yield to event loop
                await asyncio.sleep(0.1)

            if transactions_created:
                await self.portfolio.recalculate_all_positions()

        finally:
            try:
                await asyncio.to_thread(mailbox.logout)
            except Exception:
                # Best effort: closing a mailbox session that may already be closed.
                pass

        status = (
            "ok"
            if not (failed_messages or remaining_messages or deferred_messages)
            else "partial"
        )
        detail = f"{status} mode={search_mode} matched={len(uids)} target={len(targeted_uids)} remaining={remaining_messages} failed={failed_messages} deferred={deferred_messages}"
        logger.info("Mailbox scan finished: %s", detail)
        return {
            "status": status,
            "processed_messages": processed,
            "transactions_created": transactions_created,
            "skipped_existing": skipped_existing,
            "skipped_irrelevant": skipped_irrelevant,
            "failed_messages": failed_messages,
            "matched_messages": len(uids),
            "remaining_messages": remaining_messages,
            "review_messages": review_messages,
            "deferred_messages": deferred_messages,
            "detail": detail,
        }

    @staticmethod
    def _combine_scan_results(*results: dict[str, Any]) -> dict[str, Any]:
        statuses = [str(result.get("status") or "") for result in results]
        failed_messages = sum(
            int(result.get("failed_messages") or 0) for result in results
        )
        if not results or any(status not in {"ok", "partial"} for status in statuses):
            status = "error"
        elif failed_messages or "partial" in statuses:
            status = "partial"
        else:
            status = "ok"
        return {
            "status": status,
            "failed_messages": failed_messages,
            "processed_messages": sum(
                int(result.get("processed_messages") or 0) for result in results
            ),
            "transactions_created": sum(
                int(result.get("transactions_created") or 0) for result in results
            ),
            "skipped_existing": sum(
                int(result.get("skipped_existing") or 0) for result in results
            ),
            "skipped_irrelevant": sum(
                int(result.get("skipped_irrelevant") or 0) for result in results
            ),
            "detail": " + ".join(
                str(result.get("detail") or "ok") for result in results
            ),
        }

    async def test_connection(
        self, payload: GmailIntegrationTestRequest
    ) -> GmailIntegrationTestResponse:
        stored = RuntimeSettingsStore.load().gmail
        password = payload.password or stored.password
        if not password:
            raise ValueError("A Gmail app password is required to test the connection.")

        return await asyncio.to_thread(self._test_connection_sync, payload, password)

    def _test_connection_sync(self, payload, password) -> GmailIntegrationTestResponse:
        mailbox = imaplib.IMAP4_SSL(
            payload.imap_host,
            payload.imap_port,
            ssl_context=ssl.create_default_context(),
            timeout=30,
        )
        scanned = 0
        matched = 0
        sample_subjects: list[str] = []
        runtime = payload.model_dump()
        runtime["password"] = password
        try:
            mailbox.login(payload.username, password)
            status, _ = mailbox.select(payload.folder, readonly=True)
            if status != "OK":
                raise RuntimeError("gmail_folder_unavailable")
            search_mode = "UNSEEN" if payload.only_unseen else "ALL"
            status, data = mailbox.search(None, search_mode)
            if status != "OK" or not data or data[0] is None:
                raise RuntimeError("gmail_search_failed")
            message_ids = data[0].split()
            recent_ids = message_ids[-payload.fetch_limit :]

            for msg_id in recent_ids:
                status, raw_data = mailbox.fetch(msg_id, "(BODY.PEEK[])")
                if status != "OK" or not raw_data or not isinstance(raw_data[0], tuple):
                    raise RuntimeError("gmail_fetch_failed")
                scanned += 1
                message = email.message_from_bytes(raw_data[0][1])
                if self._is_allowed_message(message, type("Runtime", (), runtime)()):
                    matched += 1
                    sample_subjects.append(
                        self._decode_header(message.get("Subject", "(no subject)"))
                    )
                    if len(sample_subjects) >= 5:
                        break
            return GmailIntegrationTestResponse(
                ok=True,
                detail="Connection succeeded.",
                matched_messages=matched,
                scanned_messages=scanned,
                sample_subjects=sample_subjects,
            )
        finally:
            try:
                mailbox.close()
            except Exception as exc:
                import logging

                logging.getLogger(__name__).exception("Masked failure caught")
                pass
            mailbox.logout()

    def is_configured(
        self, *, require_enabled: bool = True, require_scope: bool = False
    ) -> bool:
        runtime = RuntimeSettingsStore.load().gmail
        return (
            self._configuration_issue(
                runtime, require_enabled=require_enabled, require_scope=require_scope
            )
            is None
        )

    def _is_scope_ready(self, runtime) -> bool:
        return bool(
            (runtime.folder.strip() and runtime.folder.strip().upper() != "INBOX")
            or runtime.allowed_senders
            or runtime.allowed_domains
            or runtime.required_subject_keywords
        )

    def _configuration_issue(
        self,
        runtime,
        *,
        require_enabled: bool,
        require_scope: bool,
    ) -> str | None:
        if require_enabled and not runtime.enabled:
            return "gmail_sync_disabled"
        if not runtime.username or not runtime.password:
            return "gmail_credentials_missing"
        if require_scope and not self._is_scope_ready(runtime):
            return "gmail_scope_required"
        return None

    def _external_id_for_uid(self, uid: str, identity: MailboxScope) -> str:
        return identity.occurrence_key(uid)

    async def _already_ingested(self, uid: str, identity: MailboxScope) -> bool:
        existing = await self._existing_receipt(uid, identity)
        if existing is None:
            return False
        metadata = existing.metadata_json or {}
        # A stored email is not proof of a posted transaction. Older versions
        # committed evidence first, so a later failure could permanently lose it.
        if metadata.get("operational_mailbox"):
            linked = await self.session.scalar(
                select(Transaction.id)
                .where(
                    Transaction.provenance_json["raw_evidence_id"].astext
                    == str(existing.id)
                )
                .limit(1)
            )
            # Include canceled/corrected transactions: reimport must not undo a
            # deliberate ledger correction.
            return (
                linked is not None or metadata.get("mailbox_status") == "needs_review"
            )
        return True

    async def _prioritize_pending_uids(
        self, uids: list[bytes], identity: MailboxScope
    ) -> list[bytes]:
        if not uids:
            return []
        external_ids = {
            self._external_id_for_uid(uid.decode("utf-8"), identity): uid
            for uid in uids
        }
        rows = []
        keys = list(external_ids)
        # Keep large historical folders below the driver's bind-parameter limit.
        for offset in range(0, len(keys), 1000):
            batch = keys[offset : offset + 1000]
            rows.extend(
                (
                    await self.session.execute(
                        select(
                            MailboxReceiptIdentity.identity_key,
                            RawEvidence.metadata_json,
                        )
                        .join(
                            RawEvidence,
                            MailboxReceiptIdentity.raw_evidence_id == RawEvidence.id,
                        )
                        .where(MailboxReceiptIdentity.identity_key.in_(batch))
                    )
                ).all()
            )
        attempted_at: dict[bytes, datetime] = {}
        for external_id, metadata in rows:
            metadata = metadata or {}
            uid = external_ids.get(external_id or metadata.get("external_id"))
            timestamp = parse_iso_datetime(metadata.get("mailbox_last_attempt_at"))
            if uid is not None and timestamp is not None:
                attempted_at[uid] = max(
                    attempted_at.get(uid, datetime.min.replace(tzinfo=UTC)), timestamp
                )
        # Fresh receipts precede retries. Stable sorting preserves server UID
        # order among equally old attempts; execution order is handled by replay.
        return sorted(
            uids,
            key=lambda uid: attempted_at.get(uid, datetime.min.replace(tzinfo=UTC)),
        )

    async def _preserve_deferred_receipt(
        self, uid: str, message: Message, identity: MailboxScope
    ):
        evidence = await self.identities.resolve(uid, message, identity)
        if (evidence.metadata_json or {}).get("identity_review", {}).get(
            "status"
        ) == "pending":
            return {"needs_reconciliation": True, "transaction_created": False}
        evidence.is_processed = True  # Operational receipt, not research evidence.
        evidence.metadata_json = {
            **(evidence.metadata_json or {}),
            "mailbox_status": "classification_deferred",
            "mailbox_last_attempt_at": datetime.now(UTC).isoformat(),
        }
        return {"classification_deferred": True}

    async def _existing_receipt(
        self, uid: str, identity: MailboxScope
    ) -> RawEvidence | None:
        return await self.identities.existing(identity.occurrence_key(uid))

    def _parse_robinhood_deterministic(
        self, body: str, subject: str = ""
    ) -> dict[str, Any] | None:
        """
        Extract explicit fields from supported broker templates without a model.
        Unmatched or incomplete documents still require classification/review.
        """
        import re

        subj_lower = subject.lower()
        body_lower = body.lower()

        # 0. Detect and Skip Marketing, Statements, and Alerts (Ignored / Irrelevant)
        is_skip = False
        skip_reason = ""

        if "confirmations are available" in subj_lower:
            is_skip = True
            skip_reason = "Statement/confirmation notification"
        elif (
            "statement is available" in subj_lower
            or "statements are available" in subj_lower
        ):
            is_skip = True
            skip_reason = "Statement notification"
        elif "action required" in subj_lower or "action required" in body_lower:
            is_skip = True
            skip_reason = "Action required / pending action notice"
        elif "pending deposit" in body_lower or "pending deposit" in subj_lower:
            is_skip = True
            skip_reason = "Pending deposit notice"
        elif ("transfer" in subj_lower and "bonus" in subj_lower) or (
            "transfer" in body_lower and "bonus" in body_lower
        ):
            is_skip = True
            skip_reason = "Transfer bonus marketing"
        elif "deposit match" in subj_lower or "deposit match" in body_lower:
            is_skip = True
            skip_reason = "Deposit match marketing"
        elif "retirement transfer" in subj_lower or "retirement transfer" in body_lower:
            is_skip = True
            skip_reason = "Retirement transfer marketing"
        elif "cash bonus" in subj_lower or "cash bonus" in body_lower:
            is_skip = True
            skip_reason = "Cash bonus marketing"
        elif "margin balance" in subj_lower:
            is_skip = True
            skip_reason = "Margin transfer bonus warning"
        elif "crypto transfer" in subj_lower:
            is_skip = True
            skip_reason = "Crypto transfer marketing"
        elif "is now on robinhood" in subj_lower:
            is_skip = True
            skip_reason = "New asset announcement"
        elif (
            "vote in the" in subj_lower
            or "proxy" in subj_lower
            or "annual meeting" in subj_lower
            or "special meeting" in subj_lower
        ):
            is_skip = True
            skip_reason = "Proxy vote/shareholder notice"
        elif "learn, open, fund" in subj_lower or "learn and trade" in subj_lower:
            is_skip = True
            skip_reason = "Learn promo"
        elif "recent login" in subj_lower:
            is_skip = True
            skip_reason = "Security login alert"
        elif (
            "order has been canceled" in subj_lower
            or "order has been cancelled" in subj_lower
        ):
            is_skip = True
            skip_reason = "Canceled order notice"
        elif "privacy" in subj_lower or "agreement" in subj_lower:
            is_skip = True
            skip_reason = "Legal/Privacy notice"
        elif "dividends, paid early" in subj_lower:
            is_skip = True
            skip_reason = "Early dividends promo"

        if is_skip:
            return {
                "action": "other",
                "quantity": 0.0,
                "ticker": "CASH",
                "price": 0.0,
                "confidence": 1.0,
                "document_type": "other",
                "notes": f"Deterministic parse: Skip ({skip_reason})",
            }

        # 1. Standard Order Executions
        # Supports: "1 share", "10 shares", "1.5 shares", "EXMPL", etc.
        order_match = re.search(
            r"order to (buy|sell) ([\d,]+(?:\.\d+)?) share[s]? of ([A-Z0-9]+)(?: .*?)? (?:has been )?executed at an average price of \$([\d,]+(?:\.\d+)?)",
            body,
            re.IGNORECASE | re.DOTALL,
        )
        if order_match:
            action, qty, ticker, price = order_match.groups()
            return {
                "action": action.lower(),
                "quantity": float(qty.replace(",", "")),
                "ticker": ticker.upper(),
                "price": float(price.replace(",", "")),
                "confidence": 1.0,
                "document_type": "order_confirmation",
                "notes": f"Deterministic parse: {action.upper()} {qty} {ticker} @ ${price}",
            }

        # 2. Dividends
        # Example: "You received a dividend of $0.13 from EXMPL"
        div_match = re.search(
            r"(?i:received a dividend of) \$([\d,.]+) (?i:from) ([A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)?)(?![a-zA-Z0-9])",
            body,
        )
        if div_match:
            amount, ticker = div_match.groups()
            return {
                "action": "dividend",
                "quantity": 0,  # Dividend quantity is usually 0 (cash)
                "ticker": ticker.upper(),
                "price": float(amount.replace(",", "")),
                "confidence": 1.0,
                "document_type": "dividend_notice",
                "notes": f"Deterministic parse: Dividend of ${amount} from {ticker}",
            }

        # 3. Deposits/Withdrawals
        # Example: "Your individual account deposit is complete ... Amount: $2,000.00"
        cash_match = re.search(
            r"(deposit|withdrawal) is complete.*?Amount:\s+\$([\d,.]+)",
            body,
            re.IGNORECASE | re.DOTALL,
        )
        if cash_match:
            action_type, amount = cash_match.groups()
            return {
                "action": (
                    "deposit" if "deposit" in action_type.lower() else "withdrawal"
                ),
                "quantity": 1.0,
                "ticker": "CASH",
                "price": float(amount.replace(",", "")),
                "confidence": 1.0,
                "document_type": "cash_activity",
                "notes": f"Deterministic parse: {action_type.capitalize()} of ${amount}",
            }

        # 4. Deposit completion (alternate layout, e.g. "Your deposit of $5,000.00 ... has completed")
        cash_match_alt = re.search(
            r"your deposit of \$([\d,.]+).*?has completed",
            body,
            re.IGNORECASE | re.DOTALL,
        )
        if cash_match_alt:
            amount = cash_match_alt.group(1)
            return {
                "action": "deposit",
                "quantity": 1.0,
                "ticker": "CASH",
                "price": float(amount.replace(",", "")),
                "confidence": 1.0,
                "document_type": "cash_activity",
                "notes": f"Deterministic parse: Deposit of ${amount} (alt template)",
            }

        # 5+. Corporate actions, transfers, options, interest, broadened cash.
        extended = self._parse_robinhood_extended(body)
        if extended:
            return extended

        return None

    @staticmethod
    def _parse_robinhood_extended(body: str) -> dict[str, Any] | None:
        """Deterministic patterns for the rest of the account lifecycle.

        Kept as a pure static method (no DB, no self) so it can be unit-tested
        against representative email bodies. Robinhood emails are templated, so
        deterministic extraction is safe — and far more trustworthy than letting
        the LLM guess a split ratio or a transferred share count.

        NOTE: the exact phrasings below are best-effort against documented
        Robinhood templates; validate against real samples and extend as needed.
        Unmatched lifecycle emails fall through to the LLM classifier.
        """
        import re

        # Stock split (forward or reverse): "... 4-for-1 stock split ..." /
        # "1-for-10 reverse split". Ratio is post/pre = first/second.
        split_match = re.search(
            r"\b([\d.]+)[\s-]for[\s-]([\d.]+)\b.{0,40}?(?:stock\s+)?(?:reverse\s+)?split",
            body,
            re.IGNORECASE | re.DOTALL,
        )
        if not split_match:
            split_match = re.search(
                r"split.{0,40}?\b([\d.]+)[\s-]for[\s-]([\d.]+)\b",
                body,
                re.IGNORECASE | re.DOTALL,
            )
        if split_match:
            ticker_match = re.search(
                r"\b([A-Z]{1,6})\b\s+(?:underwent|stock split|had a)", body
            )
            ticker = ticker_match.group(1) if ticker_match else None
            num = float(split_match.group(1))
            den = float(split_match.group(2))
            if num <= 0 or den <= 0:
                return None
            ratio = num / den
            return {
                "action": "split",
                "quantity": ratio,  # replay convention: post/pre ratio
                "ticker": (ticker or ""),
                "price": None,
                "confidence": 1.0 if ticker else 0.6,
                "document_type": "corporate_action",
                "notes": f"Deterministic parse: {split_match.group(1)}-for-{split_match.group(2)} split (ratio {ratio:g})",
            }

        # Option expiration worthless: "Your EXMPL $100 Call expired"
        # Ticker must be a real uppercase symbol (no IGNORECASE on the symbol).
        opt_exp = re.search(
            r"\b([A-Z]{1,6})\b\s*\$?[\d.,]*\s*(?:[Cc]all|[Pp]ut)\b.{0,30}?expired",
            body,
            re.DOTALL,
        )
        if opt_exp:
            return {
                "action": "expire",
                "quantity": 0.0,
                "ticker": opt_exp.group(1).upper(),
                "price": None,
                "confidence": 0.9,
                "document_type": "corporate_action",
                "notes": "Deterministic parse: option expired worthless",
            }

        # Complex corporate actions need a target security, conversion ratio,
        # strike, cash component, or tax-lot treatment before replay. Detect the
        # event deterministically, then send it to reconciliation instead of
        # guessing book mutations.
        complex_actions = (
            (
                "spinoff",
                re.compile(r"\b(?:spin[ -]?off|spun off)\b", re.IGNORECASE),
            ),
            (
                "merger",
                re.compile(
                    r"\b(?:merger|merged with|acquisition (?:closed|completed)|was acquired)\b",
                    re.IGNORECASE,
                ),
            ),
            (
                "exercise",
                re.compile(
                    r"\b(?:option|call|put|warrant)s?\b.{0,45}\bexercised\b|\bexercised\b.{0,45}\b(?:option|call|put|warrant)s?\b",
                    re.IGNORECASE | re.DOTALL,
                ),
            ),
            (
                "assign",
                re.compile(
                    r"\b(?:option|call|put)s?\b.{0,45}\bassigned\b|\bassigned\b.{0,45}\b(?:option|call|put)s?\b",
                    re.IGNORECASE | re.DOTALL,
                ),
            ),
        )
        for action, pattern in complex_actions:
            if not pattern.search(body):
                continue
            ticker_match = re.search(
                r"\b([A-Z]{1,6})\b(?=.{0,35}\b(?:option|call|put|warrant|shares?|stock|merger|spin[ -]?off))",
                body,
                re.DOTALL,
            )
            ticker = ticker_match.group(1) if ticker_match else ""
            return {
                "action": action,
                "quantity": 0.0,
                "ticker": ticker,
                "price": None,
                "confidence": 0.7 if ticker else 0.55,
                "document_type": "corporate_action",
                "notes": (
                    f"Deterministic parse: {action} detected; target security, ratio, cash component, "
                    "and lot treatment require reconciliation"
                ),
            }

        # Interest payment (cash credit). Map to a deposit-type cash entry.
        interest = re.search(
            r"(?:interest payment of|earned)\s+\$([\d,.]+)\s+in interest|interest payment of \$([\d,.]+)",
            body,
            re.IGNORECASE,
        )
        if interest:
            amount = next(g for g in interest.groups() if g)
            return {
                "action": "deposit",
                "quantity": 1.0,
                "ticker": "CASH",
                "price": float(amount.replace(",", "")),
                "confidence": 1.0,
                "document_type": "cash_activity",
                "notes": f"Deterministic parse: interest credit of ${amount}",
            }

        # Account transfer (ACATS) in/out: shares move without a buy/sell, so
        # cost basis is unknown. Don't fabricate it — flag for reconciliation.
        if re.search(
            r"account transfer.{0,40}?(?:complete|received|initiated)",
            body,
            re.IGNORECASE | re.DOTALL,
        ) or re.search(r"\bACATS\b", body):
            outgoing = bool(
                re.search(r"out of|to your other|transfer out", body, re.IGNORECASE)
            )
            return {
                "action": "transfer_out" if outgoing else "transfer_in",
                "quantity": 0.0,
                "ticker": "",
                "price": None,
                "confidence": 0.5,
                "document_type": "account_transfer",
                "notes": "Deterministic parse: account transfer detected (cost basis unknown — needs reconciliation)",
            }

        # Broadened withdrawal phrasings.
        wd = re.search(
            r"(?:withdrawal of|withdrew|transferred)\s+\$([\d,.]+)\s+to your bank",
            body,
            re.IGNORECASE,
        )
        if wd:
            amount = wd.group(1)
            return {
                "action": "withdrawal",
                "quantity": 1.0,
                "ticker": "CASH",
                "price": float(amount.replace(",", "")),
                "confidence": 1.0,
                "document_type": "cash_activity",
                "notes": f"Deterministic parse: withdrawal of ${amount}",
            }

        # Broadened deposit phrasings ("We received your $X deposit").
        dep = re.search(
            r"received your \$([\d,.]+) deposit|\$([\d,.]+) deposit was successful",
            body,
            re.IGNORECASE,
        )
        if dep:
            amount = next(g for g in dep.groups() if g)
            return {
                "action": "deposit",
                "quantity": 1.0,
                "ticker": "CASH",
                "price": float(amount.replace(",", "")),
                "confidence": 1.0,
                "document_type": "cash_activity",
                "notes": f"Deterministic parse: deposit of ${amount}",
            }

        return None

    async def _process_message(
        self,
        uid: str,
        message: Message,
        identity: MailboxScope,
        *,
        allow_model: bool = True,
        provider_message_id: str | None = None,
        raw_bytes: bytes | None = None,
    ) -> dict[str, Any]:
        subject = self._decode_header(message.get("Subject", ""))
        sender = self._decode_header(message.get("From", ""))
        body = self._extract_text_body(message)
        public_time = self._parse_email_datetime(message.get("Date"))
        evidence = await self.identities.resolve(
            uid,
            message,
            identity,
            provider_message_id=provider_message_id,
            raw_bytes=raw_bytes,
        )
        if (evidence.metadata_json or {}).get("identity_review", {}).get(
            "status"
        ) == "pending":
            # Classification may order human attention, but cannot lift this
            # identity hold or enter any posting/reconciliation path.
            outcome = await self._classify_for_attention(
                evidence,
                subject=subject,
                sender=sender,
                body=body,
                allow_model=allow_model,
            )
            await ReceiptAttentionService(self.session).refresh(evidence_id=evidence.id)
            return {
                "transaction_created": False,
                "needs_reconciliation": True,
                "evidence_id": str(evidence.id),
                "classification_deferred": outcome == "unavailable",
            }
        if await self._already_ingested(uid, identity):
            return {
                "transaction_created": False,
                "skipped_existing": True,
                "evidence_id": str(evidence.id),
            }
        # Adopted legacy evidence keeps its original transaction source identity.
        external_id = evidence.external_id or (evidence.metadata_json or {}).get(
            "external_id"
        )

        # 1. Try Deterministic Parsers first (Fast, Accurate, Free)
        classification = None
        sender_domains = {
            address.rsplit("@", 1)[-1].lower()
            for _, address in email.utils.getaddresses([sender])
            if "@" in address
        }
        if any(
            domain == "robinhood.com" or domain.endswith(".robinhood.com")
            for domain in sender_domains
        ):
            classification = self._parse_robinhood_deterministic(body, subject=subject)
        deterministic = classification is not None

        # 2. Fallback to LLM if no deterministic match found
        if not classification:
            if not allow_model:
                return await self._preserve_deferred_receipt(uid, message, identity)
            try:
                classification = await self._classify_message(
                    subject=subject, sender=sender, body=body
                )
            except (LLMProviderCooldownError, httpx.HTTPError, TimeoutError):
                # Preserve retry work without treating storage as ledger completion.
                return await self._preserve_deferred_receipt(uid, message, identity)
            except StructuredGenerationError:
                # An unusable answer for this message: it waits for a later
                # sync, and the rest of this one still uses the model.
                return {
                    **await self._preserve_deferred_receipt(uid, message, identity),
                    "answer_unusable": True,
                }

        source = await self._get_or_create_email_source()

        allowed_types = [
            "order_confirmation",
            "dividend_notice",
            "cash_activity",
            "corporate_action",
            "account_transfer",
        ]
        requires_reconciliation = self._classification_requires_reconciliation(
            classification
        )
        if classification.get("document_type") in allowed_types:
            # A model's confidence is not authorization to change the book.
            # Unverified fields and unresolved security identities are proposals.
            requires_reconciliation = (
                requires_reconciliation
                or not deterministic
                or not self._has_postable_fields(classification, public_time)
            )
        confidence_floor = 0.4 if requires_reconciliation else 0.6
        requires_reconciliation = (
            requires_reconciliation
            or classification.get("confidence", 0) < confidence_floor
        )
        if classification["document_type"] not in allowed_types:
            evidence.is_processed = True
            evidence.metadata_json = {
                **(evidence.metadata_json or {}),
                "classification": classification,
                "skipped": True,
                "operational_mailbox": False,
                "mailbox_status": "irrelevant",
                "reason": "irrelevant_content",
                "uid": uid,
            }
            await self.session.flush()
            return {
                "transaction_created": False,
                "classification": classification["document_type"],
                "skipped_irrelevant": True,
            }

        evidence.external_id = external_id
        evidence.source_item_type = "email_order_confirmation"
        evidence.metadata_json = {
            **(evidence.metadata_json or {}),
            "mailbox_classification": classification,
            "operational_mailbox": True,
            "mailbox_status": "classified",
        }
        evidence.is_processed = True
        # Time-honest: stamp when the event actually happened (email send date as
        # the best baseline; refined to the parsed transaction date below).
        evidence.event_time = public_time
        await self.session.commit()

        # Transfers and complex corporate actions cannot safely mutate the book
        # without authoritative target-security/ratio/lot details. Preserve the
        # email and queue one durable review item instead of silently discarding
        # it or fabricating a transaction.
        if requires_reconciliation:
            await self._queue_reconciliation_review(
                evidence_id=evidence.id,
                external_id=external_id,
                subject=subject,
                classification=classification,
            )
            evidence.metadata_json = {
                **(evidence.metadata_json or {}),
                "mailbox_status": "needs_review",
            }
            await self.session.commit()
            return {
                "transaction_created": False,
                "evidence_id": str(evidence.id),
                "metadata": classification,
                "needs_reconciliation": True,
                "skipped_irrelevant": False,
            }

        if (
            classification["ticker"]
            and classification["action"]
            and (classification["quantity"] is not None)
        ):
            executed_at = self._parse_datetime_fallback(
                classification.get("executed_at"),
                public_time,
            )
            # The trade's execution date is the true event_time for this evidence.
            if executed_at is not None:
                evidence.event_time = executed_at
            try:
                posted = await self.portfolio.add_sourced_transaction_by_ticker(
                    ticker=classification["ticker"],
                    txn_data=TransactionCreate(
                        action=classification["action"],
                        quantity=float(classification["quantity"]),
                        price=float(classification["price"] or 0.0),
                        executed_at=executed_at,
                        notes=classification.get("notes")
                        or f"Ingested from email: {subject}",
                        lot_type="broker_confirmation",
                        provenance_json={
                            "source": "gmail",
                            "source_type": "email_order_confirmation",
                            "source_label": "Broker confirmation email",
                            "raw_evidence_id": str(evidence.id),
                            "source_id": str(source.id),
                            "external_id": external_id,
                            "uid": uid,
                            "sender": sender,
                            "subject": subject,
                            "public_time": (
                                public_time.isoformat() if public_time else None
                            ),
                            "executed_at": (
                                executed_at.isoformat() if executed_at else None
                            ),
                            "document_type": classification.get("document_type"),
                            "confidence": classification.get("confidence"),
                            "parser": "mailbox_ingestion",
                        },
                    ),
                )
            except MailboxTransactionReconciliationRequired:
                await self._queue_reconciliation_review(
                    evidence_id=evidence.id,
                    external_id=external_id,
                    subject=subject,
                    classification=classification,
                )
                evidence.metadata_json = {
                    **(evidence.metadata_json or {}),
                    "mailbox_status": "needs_review",
                    "mailbox_reconciliation_reason": "ambiguous_legacy_transaction",
                }
                await self.session.commit()
                return {
                    "transaction_created": False,
                    "evidence_id": str(evidence.id),
                    "metadata": classification,
                    "needs_reconciliation": True,
                    "skipped_irrelevant": False,
                }
            await self.session.commit()
            return {
                "transaction_created": posted.disposition == "created",
                "transaction_reconciled": posted.disposition == "adopted",
                "transaction_id": str(posted.transaction.id),
                "evidence_id": str(evidence.id),
                "metadata": classification,
                "skipped_irrelevant": False,
            }

        return {
            "transaction_created": False,
            "evidence_id": str(evidence.id),
            "metadata": classification,
            "skipped_irrelevant": False,
        }

    @staticmethod
    def _has_postable_fields(classification: dict[str, Any], public_time) -> bool:
        from decimal import Decimal, InvalidOperation

        if public_time is None and not classification.get("executed_at"):
            return False
        action = classification.get("action")
        ticker = str(classification.get("ticker") or "")
        if not ticker or not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,19}", ticker):
            return False
        try:
            quantity = Decimal(str(classification.get("quantity")))
            price = Decimal(str(classification.get("price") or 0))
        except (InvalidOperation, ValueError):
            return False
        if not quantity.is_finite() or not price.is_finite():
            return False
        if action in {"buy", "sell"}:
            return ticker != "CASH" and quantity > 0 and price > 0
        if action in {"deposit", "withdrawal"}:
            return ticker == "CASH" and price > 0
        if action == "dividend":
            return ticker != "CASH" and price > 0
        if action == "split":
            return ticker != "CASH" and quantity > 0
        return False

    @staticmethod
    def _classification_requires_reconciliation(classification: dict[str, Any]) -> bool:
        document_type = str(classification.get("document_type") or "").strip().lower()
        action = str(classification.get("action") or "").strip().lower()
        return (
            document_type in RECONCILIATION_DOCUMENT_TYPES
            or action in RECONCILIATION_CORPORATE_ACTIONS
            # Delivery time is neither the effective time nor a unique split receipt.
            or (action == "split" and not classification.get("executed_at"))
        )

    async def _queue_reconciliation_review(
        self,
        *,
        evidence_id: UUID,
        external_id: str,
        subject: str,
        classification: dict[str, Any],
    ) -> None:
        action = str(classification.get("action") or "corporate_action").strip().lower()
        document_type = (
            str(classification.get("document_type") or "corporate_action")
            .strip()
            .lower()
        )
        item_id = uuid5(NAMESPACE_URL, f"mailbox-reconciliation:{external_id}")
        reason = (
            f"{document_type.replace('_', ' ').title()} detected via broker email ({action}). "
            "Verify execution/settlement, security identity, amounts, dates, and any corporate-action terms "
            f"against the broker document before changing the portfolio. Subject: {subject}"
        )
        existing = (
            await self.session.execute(
                select(ReviewQueueItem)
                .where(
                    ReviewQueueItem.item_id == item_id,
                    ReviewQueueItem.status.in_(["pending", "in_review"]),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.evidence_id is not None and existing.evidence_id != evidence_id:
                raise ValueError("review_receipt_provenance_conflict")
            existing.evidence_id = evidence_id
            existing.trigger_reason = reason
            existing.review_domain = "portfolio_data"
            existing.priority_score = max(float(existing.priority_score or 0), 70.0)
            return
        self.session.add(
            ReviewQueueItem(
                review_domain="portfolio_data",
                evidence_id=evidence_id,
                item_type=(
                    "account_transfer"
                    if document_type == "account_transfer"
                    else (
                        "corporate_action"
                        if document_type == "corporate_action"
                        else "mailbox_receipt"
                    )
                ),
                item_id=item_id,
                priority_score=70.0,
                trigger_reason=reason,
            )
        )

    async def _classify_for_attention(
        self,
        evidence: RawEvidence,
        *,
        subject: str,
        sender: str,
        body: str,
        allow_model: bool = True,
    ) -> str:
        """Record a held message's classification for review order only.

        It never lifts the hold or enters a posting path. Returns "classified";
        "unavailable" when a model was needed and none was available, so the
        caller can try later; or "unusable" when the model's answer could not
        be used, so this message waits for a later pass and others go ahead."""
        metadata = evidence.metadata_json or {}
        if metadata.get("mailbox_classification") or metadata.get("classification"):
            return "classified"
        sender_domains = {
            address.rsplit("@", 1)[-1].lower()
            for _, address in email.utils.getaddresses([sender])
            if "@" in address
        }
        classification = None
        if any(
            domain == "robinhood.com" or domain.endswith(".robinhood.com")
            for domain in sender_domains
        ):
            classification = self._parse_robinhood_deterministic(body, subject=subject)
        method = "deterministic" if classification is not None else "model"
        if classification is None and allow_model:
            try:
                classification = await self._classify_message(
                    subject=subject, sender=sender, body=body
                )
            except (LLMProviderCooldownError, httpx.HTTPError, TimeoutError):
                return "unavailable"
            except StructuredGenerationError:
                return "unusable"
        if classification is not None:
            evidence.metadata_json = {
                **metadata,
                "mailbox_classification": classification,
                "attention_classification": {
                    "method": method,
                    "recorded_at": datetime.now(UTC).isoformat(),
                    "raw_sha256": evidence.content_hash,
                    "purpose": "review_priority_only",
                    "input_truncated": method == "model"
                    and self._classification_body(body) != " ".join(body.split()),
                },
            }
            return "classified"
        return "unclassified"

    async def classify_held_for_attention(self, *, limit: int) -> dict[str, Any]:
        """Classify held messages, and the earlier copies they match, once.

        Holds from an import that ran without a model were never classified, so
        every one ranked as uncertain however plainly it was a promotion. A
        copy with no stored text stays unclassified, and its hold uncertain.
        Returns how many records were taken, answered, and whether a model was
        unavailable."""
        from investos.services.receipt_attention import ReceiptAttentionService

        held = (
            await self.session.scalars(
                select(RawEvidence)
                .where(
                    RawEvidence.metadata_json["identity_review"]["status"].astext
                    == "pending"
                )
                .order_by(RawEvidence.ingest_time.asc())
            )
        ).all()
        taken = answered = unusable = 0
        deferred = False
        for evidence in held:
            ids = [
                evidence.id,
                *(
                    ((evidence.metadata_json or {}).get("identity_review") or {}).get(
                        "candidate_evidence_ids"
                    )
                    or []
                ),
            ]
            changed = False
            for record_id in ids:
                record = (
                    evidence
                    if record_id == evidence.id
                    else await self.session.get(RawEvidence, UUID(str(record_id)))
                )
                metadata = (record.metadata_json or {}) if record else {}
                if (
                    record is None
                    or not record.raw_content_ref
                    or metadata.get("mailbox_classification")
                    or metadata.get("classification")
                ):
                    continue
                if taken >= limit:
                    break
                text = await self._stored_message(record)
                if text is None:
                    continue
                subject, sender, body = text
                taken += 1
                outcome = await self._classify_for_attention(
                    record, subject=subject, sender=sender, body=body
                )
                if outcome == "unavailable":
                    deferred = True
                    break
                if outcome == "unusable":
                    unusable += 1
                    continue
                answered += 1
                changed = True
            if changed:
                await ReceiptAttentionService(self.session).refresh(
                    evidence_id=evidence.id
                )
                await self.session.commit()
            if deferred or taken >= limit:
                break
        return {
            "taken": taken,
            "answered": answered,
            "unusable": unusable,
            "deferred": deferred,
        }

    async def _stored_message(self, record: RawEvidence) -> tuple[str, str, str] | None:
        try:
            raw = await self.ingestion.storage.get_object(record.raw_content_ref)
        except (OSError, ValueError):
            return None
        if (record.metadata_json or {}).get(
            "raw_content_format"
        ) == "rfc822" or record.raw_content_ref.endswith(".eml"):
            message = email.message_from_bytes(raw)
            return (
                self._decode_header(message.get("Subject", "")),
                self._decode_header(message.get("From", "")),
                self._extract_text_body(message),
            )
        return (
            record.title or "",
            record.author or "",
            raw.decode("utf-8", errors="replace"),
        )

    @staticmethod
    def _classification_body(body: str) -> str:
        return bounded_document_excerpt(body, head_chars=2200, tail_chars=700)

    async def _classify_message(
        self, *, subject: str, sender: str, body: str, model: str | None = None
    ) -> dict[str, Any]:
        # Shared model admission paces requests to each connection's real limit.
        res = await call_llm_json(
            system_prompt=(
                "Classify Gmail messages for Prophet. "
                "This Gmail path is only for portfolio-truth backfill and broker confirmations. "
                "CRITICAL: DO NOT invent trade data. If an email is a promotion, newsletter, product update, or news alert, "
                "you MUST set confidence=0.0 and ticker=null. NEVER provide a placeholder like 'EXMPL' if it is not explicitly "
                "stated as a trade execution in the text. "
                "Promotions, bonuses, newsletters, product updates, market-mover emails, and generic account notices "
                "are not order confirmations and should not be ingested into the research graph. "
                "If the message is a broker order confirmation, a dividend notice, or a cash deposit/withdrawal notice, extract the transaction fields exactly. "
                "For 'confidence', provide a score from 0.0 to 1.0 based on how certain you are this is a real transaction confirmation. "
                "For deposits/withdrawals, set document_type='cash_activity', ticker='CASH', action='deposit' or 'withdrawal', quantity=1.0, and price=amount. "
                "For dividends, set document_type='dividend_notice', action='dividend', quantity=0.0, and price=amount. "
                "For a STOCK SPLIT, set document_type='corporate_action', action='split', ticker=the symbol, and quantity=the post/pre ratio (e.g. a 4-for-1 split is 4.0, a 1-for-10 reverse split is 0.1). Only do this if the ratio is explicitly stated. "
                "For an ACCOUNT TRANSFER / ACATS (shares moving in or out of the account), set document_type='account_transfer'; do NOT invent share counts or prices — leave them empty. "
                "If a field like ticker, quantity, or price is unknown, provide an empty string for strings or 0 for numbers. Do not omit fields."
                "Otherwise classify it as newsletter or other."
            ),
            user_prompt=json.dumps(
                {
                    "subject": subject,
                    "sender": sender,
                    "body": self._classification_body(body),
                },
                ensure_ascii=True,
            ),
            schema=ORDER_CONFIRMATION_SCHEMA,
            model=model,
        )
        return res

    async def _get_or_create_email_source(self) -> Source:
        existing = (
            await self.session.execute(
                select(Source).where(Source.name == GMAIL_OPERATIONAL_SOURCE_NAME)
            )
        ).scalar_one_or_none()
        if existing:
            if existing.is_trusted:
                existing.apply_learned_trust(
                    False,
                    reason=(
                        "Operational brokerage email is portfolio input, not an "
                        "independent research source."
                    ),
                )
            return existing
        source = Source(
            name=GMAIL_OPERATIONAL_SOURCE_NAME,
            source_type="email",
            description="Operational Gmail inbox source used only for broker-confirmation backfill and sync.",
            is_trusted=False,
        )
        self.session.add(source)
        await self.session.flush()
        return source

    def _decode_header(self, value: str) -> str:
        return str(make_header(decode_header(value))).strip()

    def _extract_text_body(self, message: Message) -> str:
        """Extract text from the message, preferring plain text but falling back to stripped HTML."""
        if message.is_multipart():
            for part in message.walk():
                content_type = part.get_content_type()
                disposition = str(part.get("Content-Disposition", ""))
                if content_type == "text/plain" and "attachment" not in disposition:
                    payload = part.get_payload(decode=True) or b""
                    charset = part.get_content_charset() or "utf-8"
                    content = payload.decode(charset, errors="ignore")
                    if (
                        "<html>" in content.lower()
                        or "<!doctype" in content.lower()
                        or "<div" in content.lower()
                    ):
                        return self._clean_html(content)
                    return content
            for part in message.walk():
                if part.get_content_type() == "text/html":
                    payload = part.get_payload(decode=True) or b""
                    charset = part.get_content_charset() or "utf-8"
                    return self._clean_html(payload.decode(charset, errors="ignore"))

        payload = message.get_payload(decode=True) or b""
        charset = message.get_content_charset() or "utf-8"
        content = payload.decode(charset, errors="ignore")
        if (
            message.get_content_type() == "text/html"
            or "<html>" in content.lower()
            or "<!doctype" in content.lower()
            or "<div" in content.lower()
        ):
            return self._clean_html(content)
        return re.sub(r"\s+", " ", content).strip()

    def _clean_html(self, html: str) -> str:
        """Strip tags and hidden elements from HTML."""
        # Strip <style> and <script> blocks completely, as they waste ~97% of character length
        html = re.sub(
            r"<style[^>]*>.*?</style>", "", html, flags=re.DOTALL | re.IGNORECASE
        )
        html = re.sub(
            r"<script[^>]*>.*?</script>", "", html, flags=re.DOTALL | re.IGNORECASE
        )
        # Remove hidden elements (broker mail can include a fake ticker preheader in a display:none div)
        html = re.sub(
            r"<div[^>]*display:\s*none[^>]*>.*?</div>",
            "",
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        # Strip all tags
        text = re.sub(r"<[^>]+>", " ", html)
        # Collapse multiple spaces
        return re.sub(r"\s+", " ", text).strip()

    def _parse_email_datetime(self, value: str | None) -> datetime | None:
        if not value:
            return None
        try:
            parsed = email.utils.parsedate_to_datetime(value)
            if parsed.tzinfo is None:
                return parsed.replace(tzinfo=UTC)
            return parsed.astimezone(UTC)
        except Exception as exc:
            import logging

            logging.getLogger(__name__).exception("Masked failure caught")
            return None

    def _parse_datetime_fallback(
        self,
        value: str | None,
        fallback: datetime | None,
    ) -> datetime:
        if value:
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    return parsed.replace(tzinfo=UTC)
                return parsed.astimezone(UTC)
            except Exception as exc:
                import logging

                logging.getLogger(__name__).exception("Masked failure caught")
                pass
        return fallback or datetime.now(UTC)

    def _is_allowed_message(self, message: Message, runtime) -> bool:
        sender = self._decode_header(message.get("From", ""))
        subject = self._decode_header(message.get("Subject", ""))
        addresses = [
            address.lower()
            for _, address in email.utils.getaddresses([sender])
            if "@" in address
        ]
        normalized_subject = subject.lower()

        sender_match = True
        if runtime.allowed_senders:
            allowed_addresses = {
                address.lower()
                for _, address in email.utils.getaddresses(runtime.allowed_senders)
            }
            sender_match = any(address in allowed_addresses for address in addresses)

        domain_match = True
        if runtime.allowed_domains:
            domain_match = any(
                address.rsplit("@", 1)[-1] == domain.lower().strip().lstrip("@")
                for domain in runtime.allowed_domains
                for address in addresses
            )

        subject_match = True
        if runtime.required_subject_keywords:
            subject_match = any(
                keyword.lower() in normalized_subject
                for keyword in runtime.required_subject_keywords
            )

        return sender_match and domain_match and subject_match

    async def _record_skip(
        self,
        uid: str,
        message: Message,
        identity: MailboxScope,
        *,
        provider_message_id: str | None = None,
        raw_bytes: bytes | None = None,
    ) -> dict[str, bool]:
        """Mark a message as skipped in the database so we don't scan it again."""
        evidence = await self.identities.resolve(
            uid,
            message,
            identity,
            provider_message_id=provider_message_id,
            raw_bytes=raw_bytes,
        )
        if (evidence.metadata_json or {}).get("identity_review", {}).get(
            "status"
        ) == "pending":
            return {"needs_reconciliation": True}
        if await self._already_ingested(uid, identity):
            return {"skipped_existing": True}
        evidence.metadata_json = {
            **(evidence.metadata_json or {}),
            "skipped": True,
            "reason": "filter_rule",
            "operational_mailbox": False,
            "mailbox_status": "irrelevant",
        }
        # Flush but don't commit here, as it's part of a larger scan transaction
        await self.session.flush()
        return {"skipped_irrelevant": True}
