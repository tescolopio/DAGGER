"""`dagger setup` must report without changing anything when asked to check."""

import asyncio

from typer.testing import CliRunner

from dagger import cli, paths
from dagger.db import DatabaseManager
from dagger.identity import LocalIdentityStore, write_local_trust


def test_setup_check_reports_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("DAGGER_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("DAGGER_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(cli, "resolve_cli_executable", lambda name: None)
    result = CliRunner().invoke(cli.app, ["setup", "--check"])
    assert result.exit_code == 0, result.output
    assert "owner    not enrolled" in result.output
    assert not (tmp_path / "home").exists()


def test_setup_check_fails_when_a_tool_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("DAGGER_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.shutil, "which", lambda name: None if name == "node" else f"/usr/bin/{name}")
    monkeypatch.setattr(cli, "resolve_cli_executable", lambda name: None)
    result = CliRunner().invoke(cli.app, ["setup", "--check"])
    assert result.exit_code == 1
    assert "node     MISSING" in result.output


def test_local_trust_cannot_be_disabled_without_a_passphrase(tmp_path, monkeypatch) -> None:
    async def provision() -> None:
        data = paths.project_state_dir(tmp_path)
        data.mkdir(parents=True, exist_ok=True)
        async with DatabaseManager(data / "dagger.sqlite3", seed_path=False) as db:
            owner = await LocalIdentityStore(db).provision_local_owner()
        write_local_trust(data, owner.principal_id)

    monkeypatch.setenv("DAGGER_PROJECT", str(tmp_path))
    asyncio.run(provision())

    result = CliRunner().invoke(cli.app, ["-C", str(tmp_path), "identity", "local-trust", "disable"])

    assert result.exit_code != 0
    assert (paths.project_state_dir(tmp_path) / "local-trust.json").exists()
