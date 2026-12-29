import logging
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response

from app import __version__
from app.api import agent, auth, escort, medicine, rehab, visit_assistant
from app.db import engine

logger = logging.getLogger("app.http")
TRACE_HEADER = "X-Trace-Id"
TRACE_FORMAT = re.compile(r"[a-zA-Z0-9_-]{8,64}")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
    await engine.dispose()


def create_app() -> FastAPI:
    application = FastAPI(
        title="滴滴陪诊 API",
        description="预约、服务记录、家属进度查询和药盒信息核对",
        version=__version__,
        lifespan=lifespan,
    )
    application.include_router(auth.router)
    application.include_router(escort.router)
    application.include_router(medicine.router)
    application.include_router(agent.router)
    application.include_router(visit_assistant.router)
    application.include_router(rehab.router)

    @application.middleware("http")
    async def trace(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming = request.headers.get(TRACE_HEADER, "")
        trace_id = incoming if TRACE_FORMAT.fullmatch(incoming) else uuid.uuid4().hex
        request.state.trace_id = trace_id
        response = await call_next(request)
        response.headers[TRACE_HEADER] = trace_id
        logger.info(
            "trace_id=%s method=%s status=%s", trace_id, request.method, response.status_code
        )
        return response

    @application.get("/health", tags=["状态"])
    async def health(request: Request) -> dict[str, str]:
        return {
            "status": "ok",
            "service": "didi-escort",
            "version": __version__,
            "trace_id": request.state.trace_id,
        }

    return application


app = create_app()
