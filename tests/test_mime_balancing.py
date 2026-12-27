import asyncio

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlmodel import SQLModel

from src.core.plugin_registry import ANALYZER_REGISTRY, AnalyzerBase, register_analyzer
from src.core.task_engine import TaskEngine
from src.db.models import Document


@pytest.mark.asyncio
async def test_mime_balancing_gives_freed_slot_to_waiting_type(tmp_path, mocker):
    """One type may fill every slot, but not take a freed one while another waits."""
    # A file database gives each concurrent session its own connection.
    db = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with db.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    maker = sessionmaker(db, class_=AsyncSession, expire_on_commit=False)

    names = ["image1", "image2", "image3", "text1"]
    release = {name: asyncio.Event() for name in names}
    started = []

    mocker.patch.dict(ANALYZER_REGISTRY, clear=True)

    @register_analyzer(name="BlockingPlugin")
    class BlockingPlugin(AnalyzerBase):
        async def analyze(self, file_path, mime_type, context):
            started.append(file_path)
            await release[file_path].wait()
            return {}

    async def wait_for(condition):
        async with asyncio.timeout(5):
            while not condition():
                await asyncio.sleep(0.005)

    # Two slots at a 50% ratio: one per type while another type is waiting.
    engine = TaskEngine(maker, max_concurrent_tasks=2, mime_limit_ratio=0.5)
    jobs = []

    async def submit(name):
        mime_type = f"{name[:-1]}/test"
        async with maker() as session:
            doc = Document(path=name, mime_type=mime_type)
            session.add(doc)
            await session.commit()
        jobs.append(asyncio.create_task(engine.process_document(doc.id, mime_type)))

    try:
        # Nothing else is waiting, so images can use both slots.
        await submit("image1")
        await wait_for(lambda: started == ["image1"])
        await submit("image2")
        await wait_for(lambda: started == ["image1", "image2"])

        # Each arrival wakes the earlier waiters, which then wait behind it. So
        # submitting image3 last gives it first chance at the freed slot.
        await submit("text1")
        await wait_for(lambda: engine._queued_counts["text"] == 1)
        await submit("image3")
        await wait_for(lambda: engine._queued_counts["image"] == 1)

        release["image1"].set()
        await wait_for(lambda: len(started) == 3)
        assert started[2] == "text1"

        for event in release.values():
            event.set()
        assert await asyncio.gather(*jobs) == [True] * 4
        assert started[3] == "image3"
    finally:
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await db.dispose()
