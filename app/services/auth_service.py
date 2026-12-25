import uuid
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import account_credential, active_account
from app.core.config import get_settings
from app.core.security import Credential, decode, invalid_session, issue, verify_password
from app.models.identity import Account, DemoDevice, Patient


async def login(session: AsyncSession, *, phone: str, password: str) -> dict[str, object]:
    account = await session.scalar(
        select(Account).where(Account.phone == phone, Account.is_active.is_(True))
    )
    if account is None or not await verify_password(password, account.password_hash):
        raise HTTPException(401, detail="手机号或密码有误。")
    credential = account_credential(account)
    settings = get_settings()
    ttl = timedelta(minutes=settings.access_minutes)
    return {
        "access_token": issue(credential, "access", ttl),
        "refresh_token": issue(credential, "refresh", timedelta(days=settings.refresh_days)),
        "expires_in": int(ttl.total_seconds()),
        "principal": {
            "kind": credential.kind,
            "id": str(account.account_id),
            "role": account.role,
            "name": account.name,
        },
    }


async def refresh(session: AsyncSession, refresh_token: str) -> dict[str, object]:
    credential = decode(refresh_token, "refresh")
    await active_account(session, credential)
    ttl = timedelta(minutes=get_settings().access_minutes)
    return {
        "access_token": issue(credential, "access", ttl),
        "expires_in": int(ttl.total_seconds()),
    }


async def device_login(session: AsyncSession, device_id: uuid.UUID) -> dict[str, object]:
    device = await session.scalar(
        select(DemoDevice)
        .join(Patient)
        .where(
            DemoDevice.device_id == device_id,
            DemoDevice.is_active.is_(True),
            Patient.is_active.is_(True),
        )
    )
    if device is None:
        raise invalid_session()
    ttl = timedelta(hours=get_settings().device_hours)
    return {
        "access_token": issue(Credential(device_id, "device", device.token_version), "device", ttl),
        "expires_in": int(ttl.total_seconds()),
        "device": {"id": str(device.device_id), "patient_id": str(device.patient_id)},
    }
