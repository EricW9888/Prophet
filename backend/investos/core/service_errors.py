"""A refused request described with the service's own explanation.

Services explain refusals in their response body ("Access denied. Please
check your network settings.", "Invalid API key"). A status code alone
leaves the reader guessing whether to fix a key, a network or a quota.
"""

from __future__ import annotations

import re

import httpx

_TOKEN_LIKE = re.compile(r"[A-Za-z0-9_\-]{24,}")


def _quota_failure(body) -> str | None:
    """Google's APIs explain a quota refusal in a QuotaFailure detail of the
    google.rpc error model: which limit, for example a free tier's daily
    requests per model. Its general message only says to check the plan."""
    error = body[0] if isinstance(body, list) and body else body
    error = error.get("error") if isinstance(error, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    for detail in details if isinstance(details, list) else []:
        if not isinstance(detail, dict):
            continue
        if not str(detail.get("@type", "")).endswith("google.rpc.QuotaFailure"):
            continue
        words = [
            violation["description"]
            for violation in detail.get("violations") or []
            if isinstance(violation, dict)
            and isinstance(violation.get("description"), str)
        ]
        if words:
            return " ".join(dict.fromkeys(words))
    return None


def service_explanation(response: httpx.Response) -> str | None:
    """The service's own words from a refused response, at most 240
    characters, with anything shaped like a key or token masked."""
    # A body that is not JSON, or cannot be read, only means there are no
    # words to show; the status code still describes the failure.
    try:
        body = response.json()
    except Exception:  # best effort: fall back to the raw text
        try:
            body = response.text
        except Exception:  # best effort: no readable body
            return None
    message = _quota_failure(body) or body
    for _ in range(3):
        if isinstance(message, list) and message:
            message = message[0]
        if isinstance(message, dict):
            message = (
                message.get("error")
                or message.get("message")
                or message.get("detail")
                or ""
            )
    if not isinstance(message, str) or message.lstrip().startswith("<"):
        return None  # no words, or an error page's markup
    text = _TOKEN_LIKE.sub("…", " ".join(message.split()))[:240]
    return text or None


def describe_failure(exc: BaseException) -> str:
    """One line for a failed request: the status and the service's reason
    for an HTTP refusal, otherwise the exception's own message."""
    if isinstance(exc, httpx.HTTPStatusError):
        response = exc.response
        status = f"HTTP {response.status_code}"
        if response.reason_phrase:
            status += f" {response.reason_phrase}"
        reason = service_explanation(response)
        return f'{status}. The service says: "{reason}"' if reason else status
    message = str(exc).strip()
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__
