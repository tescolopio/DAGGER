from fastapi.testclient import TestClient
from typer.testing import CliRunner

from dagger import cli, server


class OfflineGenerator:
    def __init__(self, db, **kwargs):
        self.db = db

    async def refresh_catalog(self):
        return await self.db.list_capabilities()

    def start(self):
        pass

    async def aclose(self):
        pass


def test_workspace_switch_isolates_and_reopens_boards(
    tmp_path, monkeypatch, isolated_dagger_home
):
    a, b = tmp_path / "one", tmp_path / "two"
    a.mkdir()
    b.mkdir()
    monkeypatch.setenv("DAGGER_DATA_DIR", str(tmp_path / "shared"))
    service = server.create_standalone_app(a, generator_factory=OfflineGenerator)
    auth = {"X-Dagger-Token": service.state.api_auth_token}
    with TestClient(service, headers=auth) as client:
        first = client.get("/api/workspaces").json()["active_id"]
        project = client.get("/api/project").json()
        assert project["project"] == str(a)
        task = {"title": "unique", "auto_groom": False}
        assert client.post("/api/tasks", json=task, headers=auth).status_code == 201
        assert (
            client.post("/api/workspaces", json={"path": str(a)}, headers=auth).json()["id"] == first
        )
        assert (
            client.post(
                "/api/workspaces", json={"path": str(b / "missing")}, headers=auth
            ).status_code
            == 422
        )
        second = client.post("/api/workspaces", json={"path": str(b)}, headers=auth).json()["id"]
        assert client.post("/api/workspaces/unknown/switch", headers=auth).status_code == 404
        assert client.post(f"/api/workspaces/{second}/switch", headers=auth).is_success
        other = client.get("/api/project").json()
        assert other["project"] == str(b)
        assert other["state_dir"] != project["state_dir"]
        assert client.get("/api/tasks").json() == []
        assert (
            client.get("/api/tasks", headers={"X-Dagger-Workspace": first}).json()[0][
                "title"
            ]
            == "unique"
        )
        first_tab = {"referer": f"http://testserver/?workspace={first}"}
        assert client.get("/api/project", headers=first_tab).json() == project
        assert client.get("/api/project?workspace=unknown").status_code == 404
        assert len(client.get("/api/workspaces").json()["workspaces"]) == 2

    assert (isolated_dagger_home / "workspaces.json").is_file()
    service2 = server.create_standalone_app(generator_factory=OfflineGenerator)
    auth2 = {"X-Dagger-Token": service2.state.api_auth_token}
    with TestClient(service2, headers=auth2) as client:
        assert client.get("/api/project").json() == other
        assert client.post(f"/api/workspaces/{first}/switch", headers=auth2).is_success
        assert client.get("/api/tasks").json()[0]["title"] == "unique"


def test_cli_manages_standalone_workspace(tmp_path):
    repo = tmp_path / "cli-board"
    repo.mkdir()
    runner = CliRunner()
    result = runner.invoke(cli.app, ["workspace", "add", str(repo)])
    assert result.exit_code == 0, result.output
    key = result.output.strip().split()[0]
    assert runner.invoke(cli.app, ["workspace", "switch", key]).exit_code == 0
    assert f"* {key}" in runner.invoke(cli.app, ["workspace", "list"]).output
    assert runner.invoke(cli.app, ["workspace", "switch", "missing"]).exit_code != 0


def test_stale_board_cannot_reopen_replaced_directory(tmp_path):
    import pytest
    from dagger.workspaces import WorkspaceStore

    store = WorkspaceStore()
    active = store.add(tmp_path)
    pending = tmp_path / "pending"
    pending.mkdir()
    board = store.add(pending)
    pending.rename(tmp_path / "original")
    pending.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        store.switch(board.id)
    assert store.read().active_id == active.id


def test_browser_and_graph_socket_stay_on_selected_board(tmp_path, monkeypatch):
    a, b = tmp_path / "first", tmp_path / "second"
    a.mkdir()
    b.mkdir()
    (tmp_path / "index.html").write_text("<html></html>")
    monkeypatch.setattr(server.paths, "frontend_dist_dir", lambda: tmp_path)
    service = server.create_standalone_app(a, generator_factory=OfflineGenerator)
    with TestClient(service, headers={"X-Dagger-Token": service.state.api_auth_token}) as client:
        first = client.get("/api/workspaces").json()["active_id"]
        response = client.get("/")
        assert response.status_code == 200
        assert response.url.params["workspace"] == first
        second = client.post("/api/workspaces", json={"path": str(b)}).json()["id"]
        assert client.post(f"/api/workspaces/{second}/switch").is_success
        one, two = [service.state.runtimes[k].state for k in (first, second)]
        assert (
            one.bus is not two.bus and one.db is not two.db and one.jobs is not two.jobs
        )
        with client.websocket_connect(f"/ws/graph?workspace={first}") as ws:
            for board, run in [(two, "unrelated"), (one, "expected")]:
                client.portal.call(
                    board.bus.publish, {"event_type": "NODE_SPAWNED", "run_id": run}
                )
            assert ws.receive_json()["run_id"] == "expected"


def test_standalone_cli_selects_initial_board_on_loopback(tmp_path, monkeypatch):
    from dagger.workspaces import WorkspaceStore

    def launch(app, *, host, port):
        assert host == "127.0.0.1"
        assert port == 9010
        with TestClient(app, headers={"X-Dagger-Token": app.state.api_auth_token}) as client:
            boards = client.get("/api/workspaces").json()
            assert boards["active_id"] == WorkspaceStore().read().get().id
            assert boards["workspaces"][0]["path"] == str(tmp_path)

    monkeypatch.setattr(cli.uvicorn, "run", launch)
    result = CliRunner().invoke(
        cli.app, ["-C", str(tmp_path), "standalone", "--port", "9010"]
    )
    assert result.exit_code == 0, result.exception
    assert WorkspaceStore().read().get().path == tmp_path
