"""基于 SQLAlchemy AsyncSession 与 PostgreSQL 的 LangGraph Checkpointer。"""

from __future__ import annotations

import random
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    SerializerProtocol,
    get_checkpoint_id,
    get_checkpoint_metadata,
    writes_sort_key,
)
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.rehab import RehabCheckpoint, RehabCheckpointWrite


def _plan_uuid(thread_id: str) -> uuid.UUID:
    return uuid.UUID(str(thread_id))


class PostgresCheckpointSaver(BaseCheckpointSaver[str]):
    """将康复计划编排状态持久化至 rehab_checkpoints / rehab_checkpoint_writes。"""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        serde: SerializerProtocol | None = None,
    ) -> None:
        super().__init__(serde=serde)
        self.sessions = sessions

    def _to_tuple(
        self,
        row: RehabCheckpoint,
        writes: Sequence[RehabCheckpointWrite],
    ) -> CheckpointTuple:
        thread_id = str(row.plan_id)
        ordered = sorted(
            writes,
            key=lambda w: writes_sort_key(w.task_path, w.task_id, w.idx),
        )
        checkpoint: Checkpoint = self.serde.loads_typed(
            (row.checkpoint_type, row.checkpoint_blob)
        )
        metadata: CheckpointMetadata = self.serde.loads_typed(
            (row.metadata_type, row.metadata_blob)
        )
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": row.checkpoint_ns,
                    "checkpoint_id": row.checkpoint_id,
                }
            },
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=(
                {
                    "configurable": {
                        "thread_id": thread_id,
                        "checkpoint_ns": row.checkpoint_ns,
                        "checkpoint_id": row.parent_checkpoint_id,
                    }
                }
                if row.parent_checkpoint_id
                else None
            ),
            pending_writes=[
                (w.task_id, w.channel, self.serde.loads_typed((w.value_type, w.value_blob)))
                for w in ordered
            ],
        )

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        plan_id = _plan_uuid(config["configurable"]["thread_id"])
        checkpoint_ns: str = config["configurable"].get("checkpoint_ns", "")
        checkpoint_id = get_checkpoint_id(config)

        async with self.sessions.begin() as session:
            query = select(RehabCheckpoint).where(
                RehabCheckpoint.plan_id == plan_id,
                RehabCheckpoint.checkpoint_ns == checkpoint_ns,
            )
            if checkpoint_id:
                query = query.where(RehabCheckpoint.checkpoint_id == checkpoint_id)
            else:
                query = query.order_by(RehabCheckpoint.checkpoint_id.desc()).limit(1)
            row = await session.scalar(query)
            if row is None:
                return None
            writes = (
                await session.scalars(
                    select(RehabCheckpointWrite).where(
                        RehabCheckpointWrite.plan_id == plan_id,
                        RehabCheckpointWrite.checkpoint_ns == checkpoint_ns,
                        RehabCheckpointWrite.checkpoint_id == row.checkpoint_id,
                    )
                )
            ).all()
            return self._to_tuple(row, writes)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        async with self.sessions.begin() as session:
            query = select(RehabCheckpoint)
            if config is not None:
                plan_id = _plan_uuid(config["configurable"]["thread_id"])
                query = query.where(RehabCheckpoint.plan_id == plan_id)
                if (ns := config["configurable"].get("checkpoint_ns")) is not None:
                    query = query.where(RehabCheckpoint.checkpoint_ns == ns)
                if cid := get_checkpoint_id(config):
                    query = query.where(RehabCheckpoint.checkpoint_id == cid)
            if before and (before_id := get_checkpoint_id(before)):
                query = query.where(RehabCheckpoint.checkpoint_id < before_id)
            query = query.order_by(RehabCheckpoint.checkpoint_id.desc())
            rows = (await session.scalars(query)).all()

            items: list[CheckpointTuple] = []
            for row in rows:
                metadata = self.serde.loads_typed((row.metadata_type, row.metadata_blob))
                if filter and not all(
                    metadata.get(key) == value for key, value in filter.items()
                ):
                    continue
                writes = (
                    await session.scalars(
                        select(RehabCheckpointWrite).where(
                            RehabCheckpointWrite.plan_id == row.plan_id,
                            RehabCheckpointWrite.checkpoint_ns == row.checkpoint_ns,
                            RehabCheckpointWrite.checkpoint_id == row.checkpoint_id,
                        )
                    )
                ).all()
                items.append(self._to_tuple(row, writes))
                if limit is not None and len(items) >= limit:
                    break

        for item in items:
            yield item

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        del new_versions
        thread_id: str = config["configurable"]["thread_id"]
        plan_id = _plan_uuid(thread_id)
        checkpoint_ns: str = config["configurable"].get("checkpoint_ns", "")
        parent_id: str | None = config["configurable"].get("checkpoint_id")

        cp_type, cp_blob = self.serde.dumps_typed(checkpoint)
        meta_type, meta_blob = self.serde.dumps_typed(
            get_checkpoint_metadata(config, metadata)
        )

        async with self.sessions.begin() as session:
            stmt = (
                insert(RehabCheckpoint)
                .values(
                    plan_id=plan_id,
                    checkpoint_ns=checkpoint_ns,
                    checkpoint_id=checkpoint["id"],
                    parent_checkpoint_id=parent_id,
                    checkpoint_type=cp_type,
                    checkpoint_blob=cp_blob,
                    metadata_type=meta_type,
                    metadata_blob=meta_blob,
                )
                .on_conflict_do_update(
                    index_elements=[
                        RehabCheckpoint.plan_id,
                        RehabCheckpoint.checkpoint_ns,
                        RehabCheckpoint.checkpoint_id,
                    ],
                    set_={
                        "parent_checkpoint_id": parent_id,
                        "checkpoint_type": cp_type,
                        "checkpoint_blob": cp_blob,
                        "metadata_type": meta_type,
                        "metadata_blob": meta_blob,
                    },
                )
            )
            await session.execute(stmt)

        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint["id"],
            }
        }

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        if not writes:
            return
        plan_id = _plan_uuid(config["configurable"]["thread_id"])
        checkpoint_ns: str = config["configurable"].get("checkpoint_ns", "")
        checkpoint_id: str = config["configurable"]["checkpoint_id"]

        async with self.sessions.begin() as session:
            for idx, (channel, value) in enumerate(writes):
                write_idx = WRITES_IDX_MAP.get(channel, idx)
                val_type, val_blob = self.serde.dumps_typed(value)
                values = {
                    "plan_id": plan_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": checkpoint_id,
                    "task_id": task_id,
                    "idx": write_idx,
                    "channel": channel,
                    "value_type": val_type,
                    "value_blob": val_blob,
                    "task_path": task_path,
                }
                stmt = insert(RehabCheckpointWrite).values(**values)
                if write_idx >= 0:
                    stmt = stmt.on_conflict_do_nothing(
                        index_elements=[
                            RehabCheckpointWrite.plan_id,
                            RehabCheckpointWrite.checkpoint_ns,
                            RehabCheckpointWrite.checkpoint_id,
                            RehabCheckpointWrite.task_id,
                            RehabCheckpointWrite.idx,
                        ]
                    )
                else:
                    stmt = stmt.on_conflict_do_update(
                        index_elements=[
                            RehabCheckpointWrite.plan_id,
                            RehabCheckpointWrite.checkpoint_ns,
                            RehabCheckpointWrite.checkpoint_id,
                            RehabCheckpointWrite.task_id,
                            RehabCheckpointWrite.idx,
                        ],
                        set_={
                            "channel": channel,
                            "value_type": val_type,
                            "value_blob": val_blob,
                            "task_path": task_path,
                        },
                    )
                await session.execute(stmt)

    async def adelete_thread(self, thread_id: str) -> None:
        plan_id = _plan_uuid(thread_id)
        async with self.sessions.begin() as session:
            await session.execute(
                delete(RehabCheckpointWrite).where(RehabCheckpointWrite.plan_id == plan_id)
            )
            await session.execute(
                delete(RehabCheckpoint).where(RehabCheckpoint.plan_id == plan_id)
            )

    def get_next_version(self, current: str | None, channel: None) -> str:
        del channel
        if current is None:
            current_v = 0
        elif isinstance(current, int):
            current_v = current
        else:
            current_v = int(str(current).split(".")[0])
        return f"{current_v + 1:032}.{random.random():016}"
