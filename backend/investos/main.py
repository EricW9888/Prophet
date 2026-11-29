import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from investos.config import settings
from investos.core.request_security import api_request_allowed
from investos.core.tls import shared_ssl_context
from investos.services.agent_turn_jobs import resume_agent_turns
from investos.services.automation import AutomationCoordinator
from investos.services.live_jobs import LiveJobTracker

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Parse the CA bundle once, off the event loop, before any client exists.
    await asyncio.to_thread(shared_ssl_context)
    automation = AutomationCoordinator()
    app.state.automation = automation
    app.state.live_jobs = LiveJobTracker()
    resume_agent_turns(app.state.live_jobs)
    try:
        automation.start()
    except Exception:
        logger.exception("Failed to start automation")

    yield

    await app.state.live_jobs.shutdown()
    try:
        await automation.shutdown()
    except Exception:
        logger.exception("Failed to shut down automation")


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
