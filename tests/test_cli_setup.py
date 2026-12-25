"""`dagger setup` must report without changing anything when asked to check."""

from typer.testing import CliRunner

from dagger import cli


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
