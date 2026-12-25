import uuid
from datetime import timedelta

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.core.security import Credential, decode, issue
from app.main import create_app


async def test_health_traces_requests() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        response = await client.get("/health", headers={"X-Trace-Id": "escort_smoke_01"})
        assert response.status_code == 200
        assert response.json()["service"] == "didi-escort"
        assert response.json()["trace_id"] == response.headers["X-Trace-Id"] == "escort_smoke_01"
        assert "escort" in (await client.get("/openapi.json")).text


def test_sessions_are_bound_to_their_token_type(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as env:
        env.setenv("JWT_SECRET", "test-only-signing-secret-" * 2)
        get_settings.cache_clear()
        try:
            credential = Credential(uuid.uuid4(), "staff", 3)
            access = issue(credential, "access", timedelta(minutes=1))
            assert decode(access, "access") == credential
            with pytest.raises(HTTPException) as rejected:
                decode(access, "refresh")
            assert rejected.value.status_code == 401
        finally:
            get_settings.cache_clear()
