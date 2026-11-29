"""One verified TLS context, built once and shared by every HTTP client.

HTTPX builds a new context for each client by parsing the CA bundle
(\`ssl.create_default_context(cafile=certifi.where())\`). On 2026-11-28 the
backend's native crashes (public #391) included, in each of the three since
the last dependency change, another thread inside exactly that call: market
data built its clients on a worker thread to keep the parse off the event
loop. Building the context once removes both the repeated parse and the
concurrent one. Verification is unchanged: the same CA source and the same
checks HTTPX applies by default.
"""

from __future__ import annotations

import os
import ssl
import threading

_lock = threading.Lock()
_context: ssl.SSLContext | None = None


def shared_ssl_context() -> ssl.SSLContext:
    """The client TLS context HTTPX would build by default, built once."""
    global _context
    if _context is None:
        with _lock:
            if _context is None:
                import certifi

                if os.environ.get("SSL_CERT_FILE"):
                    context = ssl.create_default_context(
                        cafile=os.environ["SSL_CERT_FILE"]
                    )
                elif os.environ.get("SSL_CERT_DIR"):
                    context = ssl.create_default_context(
                        capath=os.environ["SSL_CERT_DIR"]
                    )
                else:
                    context = ssl.create_default_context(cafile=certifi.where())
                _context = context
    return _context
