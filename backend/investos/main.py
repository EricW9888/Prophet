import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from investos.config import settings
from investos.core.local_models import release_local_models
from investos.core.local_servers import stop_local_servers, sync_local_servers
from investos.core.loop_monitor import start_loop_monitor
from investos.core.request_security import api_request_allowed
from investos.core.tls import shared_ssl_context
from investos.services.agent_turn_jobs import (
    recover_completed_chat_exchanges,
    resume_agent_turns,
)
from investos.services.automation import AutomationCoordinator
from investos.services.live_jobs import LiveJobTracker
from investos.services.runtime_settings import RuntimeSettingsStore

logger = logging.getLogger(__name__)


def load_compiled_dependencies() -> None:
    """Import the compiled libraries that code otherwise loads lazily.

    On 2026-12-01, after an operating-system update, pandas failed halfway
    through its first import inside a job. The process kept the broken module
    and every price refresh failed for half an hour while the screens showed
    the last prices as current. Imported here, such a failure stops the
    backend at start, where the launcher restarts it and the log says why.
    """
    import exchange_calendars  # noqa: F401  (imports pandas and numpy)


@asynccontextmanager
async def lifespan(app: FastAPI):
    load_compiled_dependencies()
    loop_monitor = start_loop_monitor()
    # Parse the CA bundle once, off the event loop, before any client exists.
    await asyncio.to_thread(shared_ssl_context)
    automation = AutomationCoordinator()
    app.state.automation = automation
    app.state.live_jobs = LiveJobTracker()
    recovered = await recover_completed_chat_exchanges(app.state.live_jobs)
    if recovered:
        logger.info("Recovered %s completed Chat exchanges", recovered)
    resume_agent_turns(app.state.live_jobs)
    try:
        automation.start()
    except Exception:
        logger.exception("Failed to start automation")
    try:
        await asyncio.to_thread(sync_local_servers, RuntimeSettingsStore.load().llm)
    except Exception:
        logger.exception("Failed to start local model servers")

    yield

    loop_monitor.stop()
    await app.state.live_jobs.shutdown()
    try:
        await automation.shutdown()
    except Exception:
        logger.exception("Failed to shut down automation")
    # Prophet stopping releases the local models it loaded.
    try:
        await release_local_models(RuntimeSettingsStore.load().llm, None)
    except Exception:
        logger.exception("Failed to release local models")
    try:
        await asyncio.to_thread(stop_local_servers)
    except Exception:
        logger.exception("Failed to stop local model servers")


app = FastAPI(
    title=settings.PROJECT_NAME,
    version="0.1.0",
    lifespan=lifespan,
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in settings.FRONTEND_ORIGINS.split(",")
        if origin.strip()
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_frontend_origins = frozenset(
    origin.strip().rstrip("/")
    for origin in settings.FRONTEND_ORIGINS.split(",")
    if origin.strip()
)


@app.middleware("http")
async def enforce_local_api_boundary(request: Request, call_next):
    if request.url.path.startswith(settings.API_V1_STR):
        client_host = request.client.host if request.client else None
        if not api_request_allowed(
            method=request.method,
            client_host=client_host,
            host_header=request.headers.get("host"),
            origin=request.headers.get("origin"),
            allowed_origins=_frontend_origins,
            allow_non_loopback=settings.API_ALLOW_NON_LOOPBACK,
        ):
            return JSONResponse(
                status_code=403,
                content={
                    "detail": (
                        "Prophet's private API only accepts local requests and "
                        "state changes from an allowed frontend origin."
                    )
                },
            )
    return await call_next(request)


from investos.api.routes import api_router

app.include_router(api_router, prefix=settings.API_V1_STR)


def runtime_identity() -> dict[str, str | None]:
    build = os.environ.get("PROPHET_BACKEND_BUILD", "")
    instance = os.environ.get("PROPHET_LAUNCH_INSTANCE", "")
    return {
        "build": build if re.fullmatch(r"[0-9a-f]{64}", build) else None,
        "instance": instance if re.fullmatch(r"[0-9a-f]{32}", instance) else None,
    }


@app.get(f"{settings.API_V1_STR}/runtime-build")
async def runtime_build():
    return JSONResponse(runtime_identity(), headers={"Cache-Control": "no-store"})


@app.get("/health")
async def health_check():
    return JSONResponse(
        {"status": "ok", **runtime_identity()}, headers={"Cache-Control": "no-store"}
    )
