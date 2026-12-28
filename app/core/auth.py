import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import Credential, TokenKind, decode, invalid_session
from app.db import Session
from app.models.identity import Account, DemoDevice, Patient, Role

bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Identity:
    kind: TokenKind
    principal_id: uuid.UUID
    role: Role | None = None
    name: str | None = None
    patient_id: uuid.UUID | None = None


def account_credential(account: Account) -> Credential:
    kind: TokenKind = "guardian" if account.role == Role.GUARDIAN else "staff"
    return Credential(account.account_id, kind, account.token_version)


async def active_account(session: AsyncSession, credential: Credential) -> Account:
    account = await session.get(Account, credential.principal_id)
    if account is None or not account.is_active or account_credential(account) != credential:
        raise invalid_session()
    return account


async def current_identity(
    authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    session: Session,
) -> Identity:
    return await resolve_identity(authorization, session)


async def resolve_identity(
    authorization: HTTPAuthorizationCredentials | None, session: AsyncSession
) -> Identity:
    if authorization is None:
        raise invalid_session()
    credential = decode(authorization.credentials, "access", "device")
    if credential.kind == "device":
        device = await session.scalar(
            select(DemoDevice)
            .join(Patient)
            .where(
                DemoDevice.device_id == credential.principal_id,
                DemoDevice.is_active.is_(True),
                DemoDevice.token_version == credential.version,
                Patient.is_active.is_(True),
            )
        )
        if device is None:
            raise invalid_session()
        return Identity("device", device.device_id, patient_id=device.patient_id)

    account = await active_account(session, credential)
    return Identity(credential.kind, account.account_id, Role(account.role), account.name)


Principal = Annotated[Identity, Depends(current_identity)]


def _require_kind(identity: Identity, kind: TokenKind) -> Identity:
    if identity.kind != kind:
        raise invalid_session()
    return identity


async def current_device(identity: Principal) -> Identity:
    return _require_kind(identity, "device")


async def current_guardian(identity: Principal) -> Identity:
    return _require_kind(identity, "guardian")


def require_roles(*roles: Role) -> Callable[[Identity], Coroutine[Any, Any, Identity]]:
    async def dependency(identity: Principal) -> Identity:
        _require_kind(identity, "staff")
        if identity.role not in roles:
            raise HTTPException(403, detail="当前角色无法执行此操作。")
        return identity

    return dependency
