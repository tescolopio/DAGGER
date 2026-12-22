"""Phase 16 Automated Tests: Plan Generation, Hierarchical Backlog & Sprint Roadmap."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dagger.agents.project_planner import ProjectPlannerEngine
from dagger.project_ai import PlanningModelResponse
from dagger.project_schema import (
    DiscoveryQuestion,
    KnowledgeItem,
    ProjectRecord,
    ReadinessAssessment,
    WorkItem,
)
from dagger.project_security import (
    check_mvp_coverage,
    detect_duplicate_work_items,
    validate_task_title_specificity,
    validate_work_item_graph,
)
from dagger.server import create_app


def _sample_inputs() -> tuple[ProjectRecord, list[KnowledgeItem], list[DiscoveryQuestion], ReadinessAssessment]:
    proj = ProjectRecord(
        name="Planner Demo",
        description="Local workflow app with optional OpenAI API integration",
    )
    kis = [
        KnowledgeItem(
            project_id=proj.project_id,
            ref_code="OBJ-001",
            kind="objective",
            title="Track local milestones reliably",
            mvp=True,
            validation_status="approved",
        ),
        KnowledgeItem(
            project_id=proj.project_id,
            ref_code="REQ-001",
            kind="requirement",
            title="Create and filter tasks in SQLite",
            mvp=True,
            validation_status="approved",
        ),
        KnowledgeItem(
            project_id=proj.project_id,
            ref_code="NFR-001",
            kind="nfr",
            title="Respond under 100ms locally",
            mvp=True,
            validation_status="approved",
        ),
        KnowledgeItem(
            project_id=proj.project_id,
            ref_code="REQ-002",
            kind="requirement",
            title="Multi-device cloud sync",
            mvp=False,
            provenance="deferred",
            validation_status="draft",
        ),
    ]
    qs = [DiscoveryQuestion(project_id=proj.project_id, session_id="s1", prompt="Auth?", answer_value="Local only")]
    ra = ReadinessAssessment(project_id=proj.project_id, score=92, ready_for_planning=True)
    return proj, kis, qs, ra


def test_plan_snapshot_architecture_mermaid_tradeoffs_and_expenditure() -> None:
    engine = ProjectPlannerEngine()
    proj, kis, qs, ra = _sample_inputs()
    snapshot, releases, sprints, items = engine.generate_plan_snapshot(proj, kis, qs, ra)

    assert "flowchart TD" in snapshot.mermaid_diagrams.get("architecture", "")
    assert len(snapshot.tradeoffs) >= 1
    assert len(snapshot.expenditure_items) >= 1
    assert all(e["requires_user_approval"] is True and e["approved"] is False for e in snapshot.expenditure_items)
    assert snapshot.resource_estimates["confidence"] in ("estimated", "unknown", "unavailable")
    assert snapshot.mvp_coverage["complete"] is True
    assert len(releases) >= 1


def test_backlog_hierarchy_specificity_duplicates_graph_and_mvp_coverage() -> None:
    engine = ProjectPlannerEngine()
    proj, kis, qs, ra = _sample_inputs()
    _, _, _, items = engine.generate_plan_snapshot(proj, kis, qs, ra)

    types = {wi.item_type for wi in items}
    assert {"release", "epic", "user_story", "task", "subtask", "project_setup", "architecture_decision", "security_review", "quality_assurance", "documentation", "deployment", "research"}.issubset(types)

    graph = validate_work_item_graph(items)
    assert graph["valid"] is True, graph
    assert detect_duplicate_work_items(items) == []

    for wi in items:
        ok, err = validate_task_title_specificity(wi.title)
        assert ok, f"Invalid title {wi.title}: {err}"
        assert wi.required_capabilities
        assert wi.recommended_role

    req_dicts = [
        {"ref_code": k.ref_code, "project_id": k.project_id, "mvp": k.mvp, "status": k.validation_status}
        for k in kis
    ]
    cov = check_mvp_coverage(req_dicts, items)
    assert cov["complete"] is True


def test_ai_plan_reports_missing_approved_requirements_despite_stale_links() -> None:
    project, knowledge, questions, _ = _sample_inputs()
    knowledge[2].related_work_items = ["nonexistent-item"]
    proposal = PlanningModelResponse.model_validate({
        "executive_summary": "Local task planner",
        "objectives": ["Manage tasks"],
        "mvp_scope": ["Local tasks"],
        "tech_stack": ["SQLite"],
        "architecture_overview": "Local persistence",
        "components": [{"name": "Store", "responsibility": "Persist tasks"}],
        "testing_strategy": "Test persistence",
        "deployment_strategy": "Local installation",
        "definition_of_done": ["Tests pass"],
        "releases": [{"key": "mvp", "name": "MVP", "version": "1", "objective": "Manage tasks"}],
        "sprints": [{
            "key": "s1", "name": "Sprint 1", "sequence_number": 1,
            "goal": "Manage tasks", "release_key": "mvp", "work_item_keys": ["story"],
        }],
        "work_items": [{
            "key": "story", "title": "Create and filter local tasks",
            "description": "Persist and filter tasks.", "item_type": "user_story",
            "related_requirements": ["REQ-001"], "release_key": "mvp", "sprint_key": "s1",
            "acceptance_criteria": ["Tasks can be filtered"],
            "definition_of_done": ["Tests pass"], "test_requirements": ["Test filtering"],
        }],
    })

    with pytest.raises(ValueError) as error:
        ProjectPlannerEngine().materialize_ai_plan(
            project, proposal, knowledge, questions, strategy="milestone_based",
            first_work_item_ref="WI-001",
        )
    assert error.value.uncovered_refs == ["NFR-001"]


def test_coverage_rejects_stale_cancelled_and_foreign_work_item_links() -> None:
    requirements = [
        {
            "ref_code": "REQ-001", "project_id": "p1", "mvp": True,
            "status": "approved", "related_work_items": ["stale", "cancelled", "foreign"],
            "verification_activity": "Unverified promise",
        }
    ]
    work_items = [
        {"work_item_id": "cancelled", "project_id": "p1", "status": "Cancelled"},
        {"work_item_id": "foreign", "project_id": "p2", "status": "Backlog", "related_requirements": ["REQ-001"]},
    ]
    assert check_mvp_coverage(requirements, work_items)["uncovered_refs"] == ["REQ-001"]
    work_items.append({"work_item_id": "active", "project_id": "p1", "status": "Backlog"})
    requirements[0]["related_work_items"] = ["active"]
    assert check_mvp_coverage(requirements, work_items)["covered_refs"] == ["REQ-001"]


def test_security_validators_reject_cycles_orphans_and_generic_titles() -> None:
    ok, _ = validate_task_title_specificity("Implement backend")
    assert ok is False

    w1 = WorkItem(project_id="p1", ref_code="W-1", title="Build API router module")
    w2 = WorkItem(project_id="p1", ref_code="W-2", title="Build DB schema module", dependencies=[w1.work_item_id], parent_id="missing-parent")
    w1 = w1.model_copy(update={"dependencies": [w2.work_item_id]})
    res = validate_work_item_graph([w1, w2])
    assert res["valid"] is False
    assert res["cycles"]
    assert res["orphan_parents"]


def test_sprint_0_and_topological_order_across_all_5_strategies() -> None:
    engine = ProjectPlannerEngine()
    proj, kis, qs, ra = _sample_inputs()
    strategies = (
        "milestone_based",
        "time_based",
        "resource_capacity_based",
        "continuous_delivery",
        "manual_progression",
    )
    for strat in strategies:
        _, _, sprints, items = engine.generate_plan_snapshot(proj, kis, qs, ra, strategy=strat)
        assert sprints[0].sequence_number == 0
        seq_map = {s.sprint_id: s.sequence_number for s in sprints}
        by_id = {w.work_item_id: w for w in items}
        for w in items:
            for dep in w.dependencies:
                assert seq_map[by_id[dep].sprint_id] <= seq_map[w.sprint_id]
        assert all(s.usage_basis in ("estimated", "unavailable") for s in sprints)


class _OfflineGenerator:
    def __init__(self, *args, **kwargs):
        pass

    async def refresh_catalog(self):
        return []

    def start(self):
        pass

    async def aclose(self):
        pass


def test_sprint_crud_reorder_move_split_merge_and_transition_gates(
    tmp_path: Path, login_as_test_owner
) -> None:
    app = create_app(
        db_path=tmp_path / "sprints.db",
        checkpoint_path=tmp_path / "ckpt.db",
        container_dir=tmp_path / "containers",
        generator_factory=_OfflineGenerator,
    )
    with TestClient(app) as client:
        login_as_test_owner(client, app)
        h = {}
        r = client.post("/api/projects", headers=h, json={"name": "SprintProj", "setup_mode": "quick_setup"})
        assert r.status_code == 201
        pid = r.json()["project"]["project_id"]

        sp1 = client.post(f"/api/projects/{pid}/sprints", headers=h, json={"name": "Sprint 1", "sequence_number": 1}).json()
        sp2 = client.post(f"/api/projects/{pid}/sprints", headers=h, json={"name": "Sprint 2", "sequence_number": 2}).json()

        # Rename sprint
        r_upd = client.patch(f"/api/projects/{pid}/sprints/{sp1['sprint_id']}", headers=h, json={"name": "Sprint 1 Renamed"})
        assert r_upd.status_code == 200
        assert r_upd.json()["name"] == "Sprint 1 Renamed"

        # Create work item & move between sprints
        wi = client.post(
            f"/api/projects/{pid}/work-items",
            headers=h,
            json={"title": "Implement SQLite query helper", "item_type": "task", "sprint_id": sp1["sprint_id"]},
        ).json()
        r_mv = client.post(
            f"/api/projects/{pid}/work-items/{wi['work_item_id']}/move-sprint",
            headers=h,
            json={"sprint_id": sp2["sprint_id"]},
        )
        assert r_mv.status_code == 200
        assert r_mv.json()["sprint_id"] == sp2["sprint_id"]
        assert wi["work_item_id"] not in client.get(
            f"/api/projects/{pid}/sprints", headers=h
        ).json()[0]["work_item_ids"]
        assert wi["work_item_id"] in client.get(
            f"/api/projects/{pid}/sprints", headers=h
        ).json()[1]["work_item_ids"]

        # A sprint from another project cannot receive this work item.
        other = client.post(
            "/api/projects", headers=h, json={"name": "Other Sprint Project", "setup_mode": "quick_setup"}
        ).json()["project"]["project_id"]
        other_sprint = client.post(
            f"/api/projects/{other}/sprints", headers=h, json={"name": "Other Sprint"}
        ).json()
        assert client.post(
            f"/api/projects/{pid}/work-items/{wi['work_item_id']}/move-sprint",
            headers=h,
            json={"sprint_id": other_sprint["sprint_id"]},
        ).status_code == 409

        # Reorder sprints
        r_re = client.post(
            f"/api/projects/{pid}/sprints/reorder",
            headers=h,
            json={"sprint_ids": [sp2["sprint_id"], sp1["sprint_id"]]},
        )
        assert r_re.status_code == 200

        # Split sprint
        r_split = client.post(
            f"/api/projects/{pid}/sprints/{sp2['sprint_id']}/split",
            headers=h,
            json={"new_name": "Sprint 2B", "work_item_ids": [wi["work_item_id"]]},
        )
        assert r_split.status_code == 200
        created_id = r_split.json()["created"]["sprint_id"]
        assert r_split.json()["created"]["work_item_ids"] == [wi["work_item_id"]]
        backlog = client.get(f"/api/projects/{pid}/work-items", headers=h).json()
        moved_item = next(item for item in backlog if item["work_item_id"] == wi["work_item_id"])
        assert moved_item["sprint_id"] == created_id

        # Merge draft sprints
        r_merge = client.post(
            f"/api/projects/{pid}/sprints/merge",
            headers=h,
            json={"source_sprint_id": created_id, "target_sprint_id": sp1["sprint_id"]},
        )
        assert r_merge.status_code == 200
        assert wi["work_item_id"] in r_merge.json()["work_item_ids"]
        moved_item = next(
            item for item in client.get(f"/api/projects/{pid}/work-items", headers=h).json()
            if item["work_item_id"] == wi["work_item_id"]
        )
        assert moved_item["sprint_id"] == sp1["sprint_id"]

        # Approved sprint commitments cannot be silently edited or reordered.
        assert client.post(
            f"/api/projects/{pid}/sprints/{sp1['sprint_id']}/transition",
            headers=h,
            json={"action": "approve"},
        ).status_code == 200
        assert client.patch(
            f"/api/projects/{pid}/sprints/{sp1['sprint_id']}",
            headers=h,
            json={"goal": "Tampered"},
        ).status_code == 409
        assert client.post(
            f"/api/projects/{pid}/sprints/reorder",
            headers=h,
            json={"sprint_ids": [sp1["sprint_id"], sp2["sprint_id"]]},
        ).status_code == 409

        # Transition: cannot complete before active/approved
        r_bad_complete = client.post(
            f"/api/projects/{pid}/sprints/{sp1['sprint_id']}/transition",
            headers=h,
            json={"action": "complete"},
        )
        assert r_bad_complete.status_code == 409

        # Approve -> start -> pause -> complete
        assert client.post(f"/api/projects/{pid}/sprints/{sp1['sprint_id']}/transition", headers=h, json={"action": "approve"}).status_code == 200
        assert client.post(f"/api/projects/{pid}/sprints/{sp1['sprint_id']}/transition", headers=h, json={"action": "start"}).status_code == 200
        assert client.post(f"/api/projects/{pid}/sprints/{sp1['sprint_id']}/transition", headers=h, json={"action": "pause"}).status_code == 200
