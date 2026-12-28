import datetime as dt
import json
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.auth import bearer, resolve_identity
from app.core.config import get_settings
from app.core.security import invalid_session
from app.db import session_factory
from app.services import booking_agent, escort_service
from app.services.booking_intent import ModelUnavailable

router = APIRouter(prefix="/api/agent/patient", tags=["预约助手"])


def agent_sessions() -> async_sessionmaker[AsyncSession]:
    return session_factory


def agent_clock() -> Callable[[], dt.datetime]:
    return lambda: dt.datetime.now(dt.UTC)


Sessions = Annotated[async_sessionmaker[AsyncSession], Depends(agent_sessions)]
Clock = Annotated[Callable[[], dt.datetime], Depends(agent_clock)]


async def agent_patient(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    sessions: Sessions,
) -> uuid.UUID:
    async with sessions.begin() as session:
        identity = await resolve_identity(credentials, session)
        if identity.kind != "device" or identity.patient_id is None:
            raise invalid_session()
        return identity.patient_id


Patient = Annotated[uuid.UUID, Depends(agent_patient)]


class TurnInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    revision: int = Field(ge=0)
    message: str = Field(min_length=1, max_length=600)


class ChoiceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=0)
    index: int = Field(ge=0, le=4)
    kind: Literal["book", "cancel"] = "book"


class VersionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=0)


class ConfirmInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)
    share_with_family: bool = False


def _error(exc: escort_service.EscortError) -> HTTPException:
    code = exc.agent_code if isinstance(exc, booking_agent.AgentError) else exc.code
    return HTTPException(
        exc.status_code, {"code": code or "BOOKING_REJECTED", "message": str(exc)},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/threads", status_code=201)
async def start_thread(patient: Patient, sessions: Sessions, clock: Clock, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    async with sessions.begin() as session:
        thread = booking_agent.new_thread(session, patient)
        await session.flush()
        return await booking_agent.view(session, thread, clock())


@router.get("/threads/{thread_id}")
async def read_thread(
    thread_id: uuid.UUID, patient: Patient, sessions: Sessions, clock: Clock, response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        async with sessions.begin() as session:
            return await booking_agent.view(
                session, await booking_agent.owned_thread(session, patient, thread_id), clock()
            )
    except escort_service.EscortError as exc:
        raise _error(exc) from exc


@router.post("/threads/{thread_id}/chat", response_model=None)
async def chat(
    thread_id: uuid.UUID, body: TurnInput, patient: Patient, sessions: Sessions,
    clock: Clock, request: Request, response: Response,
) -> dict | StreamingResponse:
    response.headers["Cache-Control"] = "no-store"

    async def run() -> dict:
        try:
            return await booking_agent.chat(
                sessions, get_settings(), patient, thread_id, body.revision,
                body.message, clock(), request.state.trace_id,
            )
        except escort_service.EscortError as exc:
            raise _error(exc) from exc
        except ModelUnavailable as exc:
            raise HTTPException(503, {"code": "MODEL_UNAVAILABLE", "message": str(exc)}) from exc

    async def events() -> AsyncIterator[str]:
        yield 'event: thinking\ndata: {}\n\n'
        try:
            result = await run()
        except HTTPException as exc:
            yield f"event: assistant_error\ndata: {json.dumps(exc.detail, ensure_ascii=False)}\n\n"
        else:
            yield f"event: answer_complete\ndata: {json.dumps(jsonable_encoder(result), ensure_ascii=False)}\n\n"

    if "text/event-stream" in request.headers.get("accept", ""):
        return StreamingResponse(events(), media_type="text/event-stream", headers={
            "Cache-Control": "no-store", "X-Accel-Buffering": "no",
        })
    return await run()


@router.post("/threads/{thread_id}/choices")
async def choose(
    thread_id: uuid.UUID, body: ChoiceInput, patient: Patient,
    sessions: Sessions, clock: Clock, response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        async with sessions.begin() as session:
            thread = await booking_agent.owned_thread(session, patient, thread_id, lock=True)
            return await booking_agent.choose(session, thread, body.revision, body.index, body.kind, clock())
    except escort_service.EscortError as exc:
        raise _error(exc) from exc


@router.post("/threads/{thread_id}/abandon")
async def abandon(
    thread_id: uuid.UUID, body: VersionInput, patient: Patient,
    sessions: Sessions, clock: Clock, response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        async with sessions.begin() as session:
            thread = await booking_agent.owned_thread(session, patient, thread_id, lock=True)
            if thread.revision != body.revision:
                raise booking_agent.AgentError(409, "STALE_THREAD", "对话已更新，请查看最新内容。")
            await booking_agent.abandon(session, thread)
            return await booking_agent.view(session, thread, clock())
    except escort_service.EscortError as exc:
        raise _error(exc) from exc


@router.post("/drafts/{draft_id}/confirm")
async def confirm(
    draft_id: uuid.UUID, body: ConfirmInput, patient: Patient,
    sessions: Sessions, clock: Clock, response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        async with sessions.begin() as session:
            return await booking_agent.confirm(
                session, patient, draft_id, body.version, body.share_with_family, clock()
            )
    except escort_service.EscortError as exc:
        raise _error(exc) from exc
