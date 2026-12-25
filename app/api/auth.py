import uuid

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.core.auth import Principal
from app.db import Session
from app.services import auth_service

router = APIRouter(prefix="/api", tags=["会话"])


class Login(BaseModel):
    phone: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=72)


class Refresh(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=4096)


class DeviceLogin(BaseModel):
    device_id: uuid.UUID


@router.post("/sessions")
async def login(body: Login, session: Session) -> dict[str, object]:
    return await auth_service.login(session, phone=body.phone, password=body.password)


@router.post("/sessions/refresh")
async def refresh(body: Refresh, session: Session) -> dict[str, object]:
    return await auth_service.refresh(session, body.refresh_token)


@router.get("/sessions/current")
async def current(identity: Principal) -> dict[str, object]:
    return {
        "id": str(identity.principal_id),
        "kind": identity.kind,
        "role": identity.role,
        "name": identity.name,
    }


@router.post("/device-sessions")
async def device_login(body: DeviceLogin, session: Session) -> dict[str, object]:
    return await auth_service.device_login(session, body.device_id)
