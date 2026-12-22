"""Tests for DynamicControlPlane and all 15 /api/dynamic/* endpoints in server.py."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dagger.db import DatabaseManager
from dagger.dynamic.provider_discovery import ProviderRegistry, SimulatedProviderAdapter
from dagger.server import create_app


@pytest.mark.asyncio
async def test_all_15_dynamic_api_endpoints(tmp_path: Path, login_as_test_owner) -> None:
    app = create_app(db_path=tmp_path / "api.db", project=tmp_path)
    # Swap in deterministic SimulatedProviderAdapter so discovery needs no network
    sim_reg = ProviderRegistry(register_defaults=False)
    sim_reg.register(SimulatedProviderAdapter("codex", "Simulated Codex"))
    sim_reg.register(
        SimulatedProviderAdapter(
            "ollama",
            "Simulated Ollama",
            category="local_inference",
            cost_tier="local_free",
        )
    )

    with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as client:
        login_as_test_owner(client, app)
        project_response = client.post("/api/projects", json={"name": "Dynamic API Project"})
        assert project_response.status_code == 201
        project_id = project_response.json()["project"]["project_id"]
        # Ensure dynamic_control_plane is initialized, then swap in sim_reg
        client.get("/api/dynamic/providers")
        app.state.dynamic_control_plane.providers = sim_reg
        # 1. POST /api/dynamic/providers/discover
        r = client.post("/api/dynamic/providers/discover")
        assert r.status_code == 200
        assert r.json()["discovered_count"] == 2

        # 2. GET /api/dynamic/providers
        r = client.get("/api/dynamic/providers")
        assert r.status_code == 200
        assert len(r.json()["providers"]) == 2

        # 3. GET /api/dynamic/capabilities
        r = client.get("/api/dynamic/capabilities")
        assert r.status_code == 200
        caps = r.json()
        assert len(caps["dimensions"]) == 19
        assert len(caps["profiles"]) >= 2

        # 4. PUT /api/dynamic/capabilities/{profile_key}
        first_key = caps["profiles"][0]["profile_key"]
        r = client.put(f"/api/dynamic/capabilities/{first_key}", json={"confidence": "verified"})
        assert r.status_code == 200
        assert r.json()["profile"]["confidence"] == "verified"

        # 5. GET /api/dynamic/resources
        r = client.get("/api/dynamic/resources")
        assert r.status_code == 200
        assert len(r.json()["pools"]) == 2

        # 6. PUT /api/dynamic/resources/limits
        r = client.put(
            "/api/dynamic/resources/limits",
            json={"scope_type": "project", "scope_id": project_id, "max_usd_daily": 5.0, "max_usd_monthly": 50.0},
        )
        assert r.status_code == 200
        assert r.json()["limit"]["max_usd_daily"] == 5.0

        # 7. POST /api/dynamic/assignments/evaluate
        r = client.post(
            "/api/dynamic/assignments/evaluate",
            json={"run_id": "run-1", "task_id": "task-1", "role": "developer"},
        )
        assert r.status_code == 200
        assert r.json()["decision"]["selected_provider"] in {"codex", "ollama"}

        # 8. POST /api/dynamic/assignments/reassign
        r = client.post(
            "/api/dynamic/assignments/reassign",
            json={
                "task_id": "task-1",
                "role": "developer",
                "target_provider_id": "ollama",
                "target_model_id": "ollama-model-1",
                "run_id": "run-1",
            },
        )
        assert r.status_code == 200
        assert r.json()["decision"]["selected_provider"] == "ollama"
        assert r.json()["failover"]["reason"] == "manual_override"

        # 9. GET /api/dynamic/assignments
        r = client.get("/api/dynamic/assignments?run_id=run-1")
        assert r.status_code == 200
        assert len(r.json()["decisions"]) >= 2

        # 10. PUT /api/dynamic/policies/role/{role}
        r = client.put(
            "/api/dynamic/policies/role/developer",
            json={"scheduling_strategy": "quality_first"},
        )
        assert r.status_code == 200
        assert r.json()["policy"]["role"] == "developer"

        # 11. PUT /api/dynamic/policies/project/{project_id}
        r = client.put(
            f"/api/dynamic/policies/project/{project_id}",
            json={
                "paid_consumption_authorized": True,
                "paid_max_usd": 25.0,
                "allowed_providers": ["codex"],
                "execution_trust_confirmed": True,
            },
        )
        assert r.status_code == 200
        assert r.json()["policy"]["paid_consumption_authorized"] is True
        assert r.json()["policy"]["allowed_providers"] == ["codex"]
        assert r.json()["policy"]["execution_trust_confirmed"] is True
        invalid_provider = client.put(
            f"/api/dynamic/policies/project/{project_id}",
            json={"allowed_providers": ["not-discovered"]},
        )
        assert invalid_provider.status_code == 422

        # 12. GET /api/dynamic/policies
        r = client.get(f"/api/dynamic/policies?project_id={project_id}")
        assert r.status_code == 200
        assert len(r.json()["scheduling_strategies"]) == 6

        # 13. GET /api/dynamic/analytics
        r = client.get("/api/dynamic/analytics")
        assert r.status_code == 200
        assert "summaries" in r.json()

        # 14. GET /api/dynamic/failovers
        r = client.get("/api/dynamic/failovers?run_id=run-1")
        assert r.status_code == 200
        assert len(r.json()["events"]) >= 1

        # 15. GET /api/dynamic/audit
        r = client.get("/api/dynamic/audit")
        assert r.status_code == 200
        assert len(r.json()["events"]) >= 1
