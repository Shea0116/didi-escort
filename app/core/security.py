import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import bcrypt
import jwt
from fastapi import HTTPException

from app.core.config import get_settings

TokenKind = Literal["staff", "guardian", "device"]
TokenType = Literal["access", "refresh", "device"]
ISSUER = "didi-escort"
AUDIENCE = "didi-escort-api"


@dataclass(frozen=True)
class Credential:
    principal_id: uuid.UUID
    kind: TokenKind
    version: int


def _secret() -> str:
    secret = get_settings().jwt_secret.get_secret_value()
    if len(secret.encode()) < 32:
        raise HTTPException(503, detail="服务尚未配置会话密钥。")
    return secret


def invalid_session() -> HTTPException:
    return HTTPException(
        401, detail="登录凭证无效或已过期。", headers={"WWW-Authenticate": "Bearer"}
    )


async def hash_password(password: str) -> str:
    data = password.encode()
    if not 1 <= len(data) <= 72:
        raise ValueError("密码需要包含 1 至 72 个 UTF-8 字节。")
    return (await asyncio.to_thread(bcrypt.hashpw, data, bcrypt.gensalt(rounds=12))).decode()


async def verify_password(password: str, password_hash: str) -> bool:
    try:
        return await asyncio.to_thread(bcrypt.checkpw, password.encode(), password_hash.encode())
    except ValueError:
        return False


def issue(credential: Credential, token_type: TokenType, ttl: timedelta) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": str(credential.principal_id),
            "kind": credential.kind,
            "token_type": token_type,
            "version": credential.version,
            "iat": now,
            "exp": now + ttl,
            "iss": ISSUER,
            "aud": AUDIENCE,
        },
        _secret(),
        algorithm="HS256",
    )


def decode(token: str, *allowed: TokenType) -> Credential:
    secret = _secret()
    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            issuer=ISSUER,
            audience=AUDIENCE,
            options={"require": ["sub", "kind", "token_type", "version", "iat", "exp"]},
        )
        kind = payload["kind"]
        token_type = payload["token_type"]
        version = payload["version"]
        if (
            token_type not in allowed
            or kind not in ("staff", "guardian", "device")
            or (token_type == "device") != (kind == "device")
            or type(version) is not int
            or version < 0
        ):
            raise ValueError("invalid credential type")
        return Credential(uuid.UUID(payload["sub"]), kind, version)
    except (jwt.InvalidTokenError, ValueError, TypeError) as exc:
        raise invalid_session() from exc
