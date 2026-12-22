"""Exercise the real project router with isolated SQLite and no external provider."""
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from dagger.db import DatabaseManager
from dagger.project_schema import SprintRecord, WorkItem
from dagger.schema import KanbanTask
from dagger.server_project import create_project_router


@pytest.fixture
async def board(tmp_path):
    db = DatabaseManager(tmp_path / "audit.db", seed_path=False)
    await db.initialize()
    try:
        project, _, _ = await db.projects.create_project("Inventory")
        pid = project.project_id
        sprint = SprintRecord(project_id=pid, name="Import", status="Active", approved=True)
        await db.projects.upsert_sprint(sprint)
        app = FastAPI()
        app.include_router(create_project_router(lambda: db, lambda: None, lambda _: None))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
            yield db, sprint, client, f"/api/projects/{pid}/sprints"
    finally:
        await db.close()


@pytest.mark.parametrize("linked", [False, True])
async def test_unfinished_work_blocks_completion(board, linked):
    db, sprint, client, base = board
    item = WorkItem(project_id=sprint.project_id, sprint_id=sprint.sprint_id,
                    ref_code="WI-001", title="Import inventory from CSV")
    if linked:
        card = KanbanTask(title=item.title, project_id=item.project_id,
                          work_item_id=item.work_item_id, status="Review")
        await db.upsert_task(card)
        item.kanban_task_id = card.task_id
        item.status = "Done"
    await db.projects.upsert_work_item(item)
    url = f"{base}/{sprint.sprint_id}/transition"
    assert (await client.post(url, json={"action": "complete"})).status_code == 409
    assert not (await db.projects.get_sprint(sprint.sprint_id)).progression_gate_met
    if linked:
        await db.upsert_task(card.model_copy(update={"status": "Done"}))
    else:
        await db.projects.upsert_work_item(item.model_copy(update={"status": "Done"}))
    result = await client.post(url, json={"action": "complete"})
    assert result.status_code == 200
    assert result.json()["progression_gate_met"] is True


async def test_sprint_metadata_cannot_set_completion(board):
    db, sprint, client, base = board
    bad = {"status": "Completed", "progression_gate_met": True}
    assert (await client.post(base, json={"name": "Extra", **bad})).status_code == 422
    url = f"{base}/{sprint.sprint_id}"
    assert (await client.patch(url, json=bad)).status_code == 409
    assert (await client.patch(url, json={"name": "Tampered"})).status_code == 409
    assert (await db.projects.get_sprint(sprint.sprint_id)).name == "Import"
    draft = (await client.post(base, json={"name": "Draft"})).json()
    assert (
        await client.patch(f"{base}/{draft['sprint_id']}", json={"name": "Draft CSV"})
    ).status_code == 200


async def test_closed_sprint_cannot_restart(board):
    db, sprint, client, base = board
    url = f"{base}/{sprint.sprint_id}/transition"
    assert (await client.post(url, json={"action": "complete"})).status_code == 200
    assert (await client.post(url, json={"action": "start"})).status_code == 409


async def test_missing_member_blocks_completion(board):
    db, sprint, client, base = board
    await db.projects.upsert_sprint(sprint.model_copy(update={"work_item_ids": ["unknown"]}))
    url = f"{base}/{sprint.sprint_id}/transition"
    assert (await client.post(url, json={"action": "complete"})).status_code == 409
    assert (await db.projects.get_sprint(sprint.sprint_id)).status == "Active"


async def test_empty_sprint_can_complete(board):
    _, sprint, client, base = board
    result = await client.post(f"{base}/{sprint.sprint_id}/transition", json={"action": "complete"})
    assert result.status_code == 200
    assert result.json()["status"] == "Completed"


async def test_cancelled_unlinked_work_does_not_block_completion(board):
    db, sprint, client, base = board
    item = WorkItem(
        project_id=sprint.project_id,
        sprint_id=sprint.sprint_id,
        ref_code="WI-CANCELLED",
        title="Cancel discontinued import",
        status="Cancelled",
    )
    await db.projects.upsert_work_item(item)
    result = await client.post(f"{base}/{sprint.sprint_id}/transition", json={"action": "complete"})
    assert result.status_code == 200


async def test_linked_cancelled_item_requires_done_kanban_card(board):
    db, sprint, client, base = board
    item = WorkItem(
        project_id=sprint.project_id,
        sprint_id=sprint.sprint_id,
        ref_code="WI-LINKED",
        title="Cancel discontinued import",
        status="Cancelled",
    )
    card = KanbanTask(
        title=item.title,
        project_id=item.project_id,
        work_item_id=item.work_item_id,
        status="Failed",
    )
    await db.upsert_task(card)
    item.kanban_task_id = card.task_id
    await db.projects.upsert_work_item(item)
    result = await client.post(f"{base}/{sprint.sprint_id}/transition", json={"action": "complete"})
    assert result.status_code == 409
