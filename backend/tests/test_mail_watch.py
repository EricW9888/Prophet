"""Mail is read as it arrives: an IMAP IDLE session (RFC 2177) on the receipts
folder wakes the mail sync, and the sync's interval remains the fallback."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from apscheduler.schedulers.base import STATE_RUNNING

from investos.config import settings
from investos.services import mailbox
from investos.services.automation import AutomationCoordinator, JobTelemetry
from investos.services.mailbox import MailWatch, idle_for_mail, watch_for_mail
from investos.services.runtime_settings import RuntimeSettingsStore

RUNTIME = SimpleNamespace(
    imap_host="imap.example.test",
    imap_port=993,
    username="reader@example.test",
    password="app-password",
    folder="Receipts",
)


class ScriptedServer:
    """Answers one IMAP session from a script of server lines."""

    def __init__(self, lines, *, idle=True, next_uids=("10", "10")):
        self.lines = list(lines)
        self.idle = idle
        self.next_uids = list(next_uids)
        self.sent: list[bytes] = []
        self.logged_out = False
        self.closed = False

    def login(self, username, password):
        return "OK", [b"logged in"]

    def select(self, folder, readonly=False):
        assert readonly, "the watch never changes the mailbox"
        self.current = self.next_uids.pop(0)
        return "OK", [b"5"]

    def response(self, code):
        assert code == "UIDNEXT"
        return code, [self.current.encode()]

    def capability(self):
        return "OK", [b"IMAP4rev1 IDLE" if self.idle else b"IMAP4rev1"]

    def send(self, data):
        self.sent.append(data)

    def readline(self):
        line = self.lines.pop(0)
        if isinstance(line, BaseException):
            raise line
        return line

    def socket(self):
        return self

    def settimeout(self, seconds):
        pass

    def logout(self):
        self.logged_out = True

    def shutdown(self):
        self.closed = True


def _serve(monkeypatch, server):
    monkeypatch.setattr(mailbox.imaplib, "IMAP4_SSL", lambda *args, **kwargs: server)


def test_new_mail_during_idle_ends_the_session_with_the_new_next_uid(monkeypatch):
    server = ScriptedServer(
        [b"+ idling\r\n", b"* 6 EXISTS\r\n", b"PIDLE OK IDLE terminated\r\n"],
        next_uids=("10", "11"),
    )
    _serve(monkeypatch, server)
    accepted = Mock()

    assert idle_for_mail(RUNTIME, on_idle=accepted) == MailWatch("10", "11", True)
    accepted.assert_called_once()
    assert server.sent == [b"PIDLE IDLE\r\n", b"DONE\r\n"]
    assert server.logged_out and server.closed


def test_a_quiet_period_ends_without_mail_and_closes_the_session(monkeypatch):
    server = ScriptedServer([b"+ idling\r\n", b"* OK Still here\r\n", TimeoutError()])
    _serve(monkeypatch, server)

    assert idle_for_mail(RUNTIME, renew_seconds=60) == MailWatch("10", "10", False)
    # A timed-out socket cannot be read again; the session is closed, not ended.
    assert server.sent == [b"PIDLE IDLE\r\n"]
    assert server.closed


def test_mail_announced_before_idle_is_accepted_still_counts(monkeypatch):
    server = ScriptedServer(
        [b"* 6 EXISTS\r\n", b"+ idling\r\n", b"PIDLE OK IDLE terminated\r\n"],
        next_uids=("10", "11"),
    )
    _serve(monkeypatch, server)

    assert idle_for_mail(RUNTIME).arrived is True


def test_a_server_without_idle_is_left_to_the_interval(monkeypatch):
    server = ScriptedServer([], idle=False)
    _serve(monkeypatch, server)

    assert idle_for_mail(RUNTIME) is None
    assert server.sent == [] and server.closed


@pytest.fixture
def gmail_on(monkeypatch):
    runtime = SimpleNamespace(gmail=SimpleNamespace(enabled=True, **vars(RUNTIME)))
    monkeypatch.setattr(RuntimeSettingsStore, "load", lambda *args: runtime)
    return runtime


async def test_the_watch_wakes_the_sync_for_mail_that_arrived_and_mail_it_missed(
    monkeypatch, gmail_on
):
    sessions = iter(
        [
            MailWatch("10", "10", False),
            # Two messages came between sessions, while none was open.
            MailWatch("12", "12", False),
            MailWatch("12", "13", True),
            MailWatch("13", "13", False),
            None,
        ]
    )
    monkeypatch.setattr(
        mailbox, "idle_for_mail", lambda runtime, on_idle: next(sessions)
    )
    woken = Mock()
    watching: list[bool] = []

    await watch_for_mail(woken, watching.append)

    assert woken.call_count == 2
    assert watching == [True, True, True, True, False]


async def test_an_interrupted_watch_backs_off_and_resumes(monkeypatch, gmail_on):
    sessions = iter(
        [
            OSError("connection reset"),
            OSError("connection reset"),
            MailWatch("10", "10", False),
            None,
        ]
    )

    def session(runtime, on_idle):
        result = next(sessions)
        if isinstance(result, BaseException):
            raise result
        return result

    waits: list[float] = []

    async def wait(seconds):
        waits.append(seconds)

    monkeypatch.setattr(mailbox, "idle_for_mail", session)
    monkeypatch.setattr(mailbox.asyncio, "sleep", wait)
    watching: list[bool] = []

    await watch_for_mail(Mock(), watching.append)

    assert waits == [15, 30]
    assert watching == [False, False, True, False]


async def test_the_watch_stops_when_gmail_sync_is_off(monkeypatch, gmail_on):
    gmail_on.gmail.enabled = False
    monkeypatch.setattr(
        mailbox, "idle_for_mail", Mock(side_effect=AssertionError("no login"))
    )
    watching: list[bool] = []

    await watch_for_mail(Mock(), watching.append)

    assert watching == [False]


async def test_the_coordinator_holds_one_watch_per_account(monkeypatch):
    monkeypatch.setattr(settings, "AUTOMATION_ENABLED", True)
    coordinator = AutomationCoordinator()
    monkeypatch.setattr(coordinator.scheduler, "state", STATE_RUNNING)
    coordinator.telemetry["gmail_sync"] = JobTelemetry("gmail_sync", 86400)
    started: list[asyncio.Event] = []

    async def watch(on_new_mail, on_watching):
        on_watching(True)
        started.append(asyncio.Event())
        await started[-1].wait()

    monkeypatch.setattr(mailbox, "watch_for_mail", watch)
    gmail = SimpleNamespace(enabled=True, **vars(RUNTIME))

    coordinator._sync_mail_watch(gmail)
    coordinator._sync_mail_watch(gmail)
    await asyncio.sleep(0)
    assert len(started) == 1
    assert coordinator.telemetry["gmail_sync"].watching is True

    gmail.enabled = False
    coordinator._sync_mail_watch(gmail)
    await asyncio.sleep(0)
    assert coordinator._mail_watch is None
    assert coordinator.telemetry["gmail_sync"].watching is False

    gmail.enabled = True
    coordinator._sync_mail_watch(gmail)
    await asyncio.sleep(0)
    assert len(started) == 2
    await coordinator._stop_mail_watch()


def test_a_closed_session_says_when_and_what_the_server_said_last(monkeypatch):
    server = ScriptedServer([b"+ idling\r\n", b"* BYE Session expired\r\n", b""])
    _serve(monkeypatch, server)

    with pytest.raises(ConnectionError, match="during IDLE.*BYE Session expired"):
        idle_for_mail(RUNTIME)
    assert server.closed


async def test_the_watch_is_reported_live_once_the_server_accepts_idle(
    monkeypatch, gmail_on
):
    """A session lasts up to 29 minutes; the watch is live from its start."""
    seen: list[bool] = []
    idle = asyncio.Event()

    def session(runtime, on_idle):
        on_idle()
        idle.set()
        return None

    monkeypatch.setattr(mailbox, "idle_for_mail", session)
    await watch_for_mail(Mock(), seen.append)

    assert idle.is_set()
    # Live from the start of the session, then off when the watch ends, in
    # that order however the threads are scheduled.
    assert seen == [True, False]
