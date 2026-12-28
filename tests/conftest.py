from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from app.core.config import get_settings


@pytest_asyncio.fixture
async def db_conn() -> AsyncIterator[AsyncConnection]:
    raw = get_settings().database_url_test
    if not raw:
        pytest.skip("未配置隔离的 PostgreSQL 测试库。")
    url = make_url(raw)
    if url.host not in ("localhost", "127.0.0.1", "::1") or not (url.database or "").endswith(
        "_test"
    ):
        pytest.fail("测试库必须使用回环地址，库名以 _test 结尾。")

    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                yield connection
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


pytest_plugins = ["tests.agent_support"]
