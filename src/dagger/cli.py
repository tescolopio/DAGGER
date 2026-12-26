"""Command-line entry point for the local control plane.

`dagger` with no subcommand works like `claude` or `agy`: run it inside any repository
and it starts DAGGER for that repository, serves the UI and opens it in a browser.
"""

import asyncio
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

import typer
import uvicorn
from click.core import ParameterSource

from dagger import paths
from dagger.chat import ChatError, run_chat, server_record
from dagger.identity import write_local_trust
from dagger.providers.executables import resolve_cli_executable

app = typer.Typer(
    help="DAGGER: run it inside a repository to orchestrate agents on that repository.",
    no_args_is_help=False,
)

_DEFAULT_PORT = 8420
_PORT_SEARCH = 20


def _select_project(project: Path | None) -> Path:
    """Resolve the project once and pin it in the environment for the server process."""
    try:
        root = paths.resolve_project(project)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--project") from exc
    os.environ[paths.ENV_PROJECT] = str(root)
    return root


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def _pick_port(host: str, preferred: int, explicit: bool) -> int:
    if explicit or _port_free(host, preferred):
        return preferred
    # Another project's DAGGER may hold the default port; take the next free one.
    for candidate in range(preferred + 1, preferred + _PORT_SEARCH):
        if _port_free(host, candidate):
            return candidate
    raise typer.BadParameter(f"no free port in {preferred}-{preferred + _PORT_SEARCH - 1}", param_hint="--port")


def _launch(project: Path, host: str, port: int, open_browser: bool) -> None:
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}"
    ui_built = (paths.frontend_dist_dir() / "index.html").is_file()
    typer.echo(f"DAGGER  project: {project}")
    typer.echo(f"        state:   {paths.project_state_dir(project)}")
    typer.echo(f"        models:  {url}/registry")
    if ui_built:
        typer.echo(f"        ui:      {url}")
    else:
        typer.echo(f"        api:     {url}  (UI not built: run `npm run build` in {paths.install_root() / 'frontend'})")
    if open_browser and ui_built:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    _serve(project, host, port)


def _serve(project: Path, host: str, port: int) -> None:
    with server_record(paths.project_state_dir(project), port):
        uvicorn.run("dagger.server:app", host=host, port=port)


def _run_step(cmd: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run an external command, failing cleanly on OS errors."""
    try:
        return subprocess.run(
            cmd,
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        typer.echo(f"Error running {' '.join(cmd)}: {exc}", err=True)
        raise typer.Exit(1) from exc


def _command_error(result: subprocess.CompletedProcess[str]) -> str:
    detail = (result.stderr or result.stdout or "").strip()
    return detail or f"exited with status {result.returncode}"


def _run_self_update(
    *,
    skip_pull: bool = False,
    reinstall: bool = False,
    no_frontend: bool = False,
) -> None:
    """Update DAGGER in place (editable git checkout or uv tool upgrade)."""
    root = paths.install_root()

    if not (root / ".git").exists():
        uv = shutil.which("uv")
        if uv is None:
            typer.echo(
                "Error: DAGGER is not running from a git checkout and `uv` was not found on PATH.\n"
                "Upgrade manually with: uv tool upgrade dagger-control-plane "
                "(or pip install --upgrade dagger-control-plane)",
                err=True,
            )
            raise typer.Exit(1)
        cmd = [uv, "tool", "upgrade", "dagger-control-plane"]
        typer.echo(f"Upgrading DAGGER via uv: {' '.join(cmd)}")
        result = _run_step(cmd)
        if result.returncode != 0:
            typer.echo(f"Error: uv tool upgrade failed: {_command_error(result)}", err=True)
            raise typer.Exit(1)
        typer.echo("DAGGER upgraded. Restart any running `dagger` server to pick up the updated version.")
        return

    steps_run: list[str] = []
    changed_files: set[str] = set()

    if not skip_pull:
        git = shutil.which("git")
        if git is None:
            typer.echo(
                "Error: `git` not found on PATH; cannot pull updates (re-run with `dagger update --skip-pull`).",
                err=True,
            )
            raise typer.Exit(1)

        status = _run_step([git, "-C", str(root), "status", "--porcelain"])
        if status.returncode != 0:
            typer.echo(f"Error checking git status in {root}: {_command_error(status)}", err=True)
            raise typer.Exit(1)
        if status.stdout.strip():
            typer.echo(
                f"Error: DAGGER checkout at {root} has uncommitted changes. "
                "Commit or stash them first, or re-run with `dagger update --skip-pull`.",
                err=True,
            )
            raise typer.Exit(1)

        branch = _run_step([git, "-C", str(root), "symbolic-ref", "--short", "-q", "HEAD"])
        if branch.returncode != 0 or not branch.stdout.strip():
            typer.echo(
                f"Error: DAGGER checkout at {root} is in a detached HEAD state. "
                f"Check out a branch (e.g. `git -C {root} checkout main`) or re-run with `dagger update --skip-pull`.",
                err=True,
            )
            raise typer.Exit(1)

        old_rev = _run_step([git, "-C", str(root), "rev-parse", "--short", "HEAD"])
        if old_rev.returncode != 0 or not old_rev.stdout.strip():
            typer.echo(f"Error reading current commit in {root}: {_command_error(old_rev)}", err=True)
            raise typer.Exit(1)
        old_sha = old_rev.stdout.strip()

        typer.echo(f"Pulling latest DAGGER updates in {root} ({branch.stdout.strip()} @ {old_sha})...")
        pull = _run_step([git, "-C", str(root), "pull", "--ff-only"])
        if pull.returncode != 0:
            typer.echo(f"Error: git pull --ff-only failed: {_command_error(pull)}", err=True)
            raise typer.Exit(1)

        new_rev = _run_step([git, "-C", str(root), "rev-parse", "--short", "HEAD"])
        if new_rev.returncode != 0 or not new_rev.stdout.strip():
            typer.echo(f"Error reading updated commit in {root}: {_command_error(new_rev)}", err=True)
            raise typer.Exit(1)
        new_sha = new_rev.stdout.strip()

        if new_sha != old_sha:
            diff = _run_step([git, "-C", str(root), "diff", "--name-only", old_sha, new_sha])
            if diff.returncode == 0:
                changed_files = {line.strip() for line in diff.stdout.splitlines() if line.strip()}
            typer.echo(f"Updated checkout: {old_sha} -> {new_sha}")
            steps_run.append(f"git pull ({old_sha} -> {new_sha})")
        else:
            typer.echo(f"Checkout already up to date ({new_sha}).")
    else:
        typer.echo(f"Skipping git pull for {root} (--skip-pull).")

    deps_changed = any(path in {"pyproject.toml", "uv.lock"} for path in changed_files)
    if reinstall or deps_changed:
        uv = shutil.which("uv")
        if uv is not None:
            install_cmd = [uv, "tool", "install", "--editable", str(root), "--reinstall"]
        else:
            install_cmd = [sys.executable, "-m", "pip", "install", "-e", str(root)]
        typer.echo(f"Refreshing Python install: {' '.join(install_cmd)}")
        install_res = _run_step(install_cmd)
        if install_res.returncode != 0:
            typer.echo(f"Error: Python install refresh failed: {_command_error(install_res)}", err=True)
            raise typer.Exit(1)
        steps_run.append("python reinstall")

    frontend_dir = root / "frontend"
    if not no_frontend and (frontend_dir / "package.json").is_file():
        frontend_changed = any(path.startswith("frontend/") for path in changed_files)
        lock_changed = "frontend/package-lock.json" in changed_files
        node_modules_missing = not (frontend_dir / "node_modules").is_dir()
        dist_missing = not (frontend_dir / "dist" / "index.html").is_file()
        need_npm_ci = node_modules_missing or lock_changed
        need_build = frontend_changed or dist_missing or skip_pull or reinstall or need_npm_ci

        if need_npm_ci or need_build:
            npm = shutil.which("npm")
            if npm is None:
                typer.echo(
                    "Error: `npm` not found on PATH; cannot rebuild frontend UI (use `--no-frontend` to skip).",
                    err=True,
                )
                raise typer.Exit(1)
            if need_npm_ci:
                typer.echo(f"Installing frontend dependencies in {frontend_dir}...")
                ci_res = _run_step([npm, "ci"], cwd=frontend_dir)
                if ci_res.returncode != 0:
                    typer.echo(f"Error: npm ci failed: {_command_error(ci_res)}", err=True)
                    raise typer.Exit(1)
                steps_run.append("npm ci")
            if need_build:
                typer.echo(f"Building frontend UI in {frontend_dir}...")
                build_res = _run_step([npm, "run", "build"], cwd=frontend_dir)
                if build_res.returncode != 0:
                    typer.echo(f"Error: npm run build failed: {_command_error(build_res)}", err=True)
                    raise typer.Exit(1)
                steps_run.append("frontend build")

    if steps_run:
        typer.echo(f"Update complete ({', '.join(steps_run)}).")
    else:
        typer.echo("DAGGER is already up to date; no rebuild steps needed.")
    typer.echo("Restart any running `dagger` server to pick up the updated version.")


def _update_flag_callback(ctx: typer.Context, value: bool) -> None:
    if not value or ctx.resilient_parsing:
        return
    _run_self_update()
    raise typer.Exit(0)


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    project: Path | None = typer.Option(
        None, "--project", "-C", help="Repository to work on (default: git root of the current directory)."
    ),
    host: str = typer.Option("127.0.0.1", help="Interface to bind; defaults to loopback."),
    port: int = typer.Option(_DEFAULT_PORT, min=1, max=65535, help="HTTP port (next free one if taken)."),
    no_browser: bool = typer.Option(False, "--no-browser", help="Do not open the UI in a browser."),
    update: bool = typer.Option(
        False,
        "--update",
        is_eager=True,
        callback=_update_flag_callback,
        help="Update DAGGER in place (pull, reinstall if needed, rebuild UI) and exit.",
    ),
) -> None:
    """Start DAGGER for the current repository and open its UI."""
    if ctx.invoked_subcommand in {"update", "workspace", "standalone"}:
        ctx.obj = project
        return
    root = _select_project(project)
    if ctx.invoked_subcommand is not None:
        return
    port_explicit = ctx.get_parameter_source("port") not in (None, ParameterSource.DEFAULT)
    _launch(root, host, _pick_port(host, port, port_explicit), open_browser=not no_browser)


workspace_cli = typer.Typer(help="Manage standalone boards.")
app.add_typer(workspace_cli, name="workspace")


@workspace_cli.command("list")
def workspace_list() -> None:
    from dagger.workspaces import WorkspaceStore

    boards = WorkspaceStore().read()
    for board in boards.workspaces:
        typer.echo(f"{'*' if board.id == boards.active_id else ' '} {board.id} {board.path}")


@workspace_cli.command("add")
def workspace_add(path: Path) -> None:
    from dagger.workspaces import WorkspaceStore

    try:
        board = WorkspaceStore().add(path)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(f"{board.id} {board.path}")


@workspace_cli.command("switch")
def workspace_switch(key: str) -> None:
    from dagger.workspaces import WorkspaceStore

    try:
        board = WorkspaceStore().switch(key)
    except (KeyError, ValueError) as exc:
        raise typer.BadParameter(f"Workspace unavailable: {key}") from exc
    typer.echo(f"{board.id} {board.path}")


@app.command()
def standalone(
    ctx: typer.Context,
    host: str = typer.Option("127.0.0.1"),
    port: int = typer.Option(_DEFAULT_PORT, min=1, max=65535),
) -> None:
    """Serve persistent boards. Use -C to select an initial workspace."""
    from dagger.server import create_standalone_app

    uvicorn.run(create_standalone_app(ctx.obj), host=host, port=port)


@app.command("update")
def update_cmd(
    skip_pull: bool = typer.Option(False, "--skip-pull", help="Skip `git pull` (useful with local edits)."),
    reinstall: bool = typer.Option(False, "--reinstall", help="Force refreshing the Python editable install."),
    no_frontend: bool = typer.Option(False, "--no-frontend", help="Skip rebuilding the frontend UI."),
) -> None:
    """Update DAGGER in place from any directory."""
    _run_self_update(skip_pull=skip_pull, reinstall=reinstall, no_frontend=no_frontend)


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", help="Interface to bind; defaults to loopback."),
    port: int = typer.Option(_DEFAULT_PORT, min=1, max=65535, help="HTTP port."),
) -> None:
    """Start the HTTP and WebSocket server without opening a browser."""
    _serve(paths.resolve_project(), host, port)


@app.command()
def chat() -> None:
    """Work through a project in the terminal: questions, plan, approval and runs."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        typer.echo("`dagger chat` needs an interactive terminal.", err=True)
        raise typer.Exit(2)
    try:
        run_chat(
            paths.resolve_project(),
            lambda: _pick_port("127.0.0.1", _DEFAULT_PORT, False),
            ask=lambda text: typer.prompt(text, default="", show_default=False),
            ask_secret=lambda text: typer.prompt(text, hide_input=True),
            say=typer.echo,
        )
    except ChatError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    except (KeyboardInterrupt, typer.Abort):
        typer.echo("\nLeft the chat. Run `dagger chat` to resume.")


@app.command()
def info() -> None:
    """Show which project DAGGER would use and where it keeps state."""
    project = paths.resolve_project()
    typer.echo(f"project:     {project}")
    typer.echo(f"state:       {paths.project_state_dir(project)}")
    typer.echo(f"containers:  {paths.writable_containers_dir(project)}")
    typer.echo(f"install:     {paths.install_root()}")
    typer.echo(f"ui built:    {(paths.frontend_dist_dir() / 'index.html').is_file()}")


def _instance_owners(database: Path) -> list[str]:
    """Active enrolled instance owners, or none when the project has no database yet."""
    if not database.is_file():
        return []
    with sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True) as conn:
        rows = conn.execute(
            "SELECT principal_id FROM identity_principals WHERE kind = 'human' "
            "AND instance_owner = 1 AND disabled_at IS NULL"
        ).fetchall()
    return [row[0] for row in rows]


def _passwordless_owner(database: Path) -> bool:
    """True while the only way in is the automatic local owner's local trust."""
    if not database.is_file():
        return False
    with sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True) as conn:
        return conn.execute(
            "SELECT 1 FROM identity_principals WHERE kind = 'human' AND instance_owner = 1 "
            "AND disabled_at IS NULL AND password_digest IS NULL"
        ).fetchone() is not None


identity_cli = typer.Typer(help="Manage local human and agent identities.")
app.add_typer(identity_cli, name="identity")


@identity_cli.command("local-trust")
def identity_local_trust(action: str) -> None:
    """Enable, disable, or inspect no-login PERSONAL_LOCAL owner access."""
    project = paths.resolve_project()
    data = paths.project_state_dir(project)
    config = data / "local-trust.json"
    if action == "status":
        typer.echo("Local trust is configured." if config.exists() else "Local trust is disabled.")
        return
    if action == "disable":
        if _passwordless_owner(data / "dagger.sqlite3"):
            raise typer.BadParameter(
                "The local owner has no passphrase, so this would lock you out. "
                "Run `dagger identity enroll-owner` first."
            )
        config.unlink(missing_ok=True)
        typer.echo("Local trust disabled.")
        return
    if action != "enable":
        raise typer.BadParameter("Choose enable, disable, or status.")
    if os.environ.get("DAGGER_DEPLOYMENT_PROFILE", "PERSONAL_LOCAL").strip().upper() != "PERSONAL_LOCAL":
        raise typer.BadParameter("Local trust is available only in PERSONAL_LOCAL.")
    database = data / "dagger.sqlite3"
    try:
        owners = _instance_owners(database)
    except sqlite3.Error as exc:
        raise typer.BadParameter(f"Cannot read the existing owner: {exc}") from exc
    if len(owners) != 1:
        raise typer.BadParameter("Exactly one active, enrolled instance owner is required.")
    write_local_trust(data, owners[0])
    typer.echo(
        "Local trust enabled: local clients can act as the enrolled owner without signing in. "
        "Project membership and approval controls remain in effect."
    )


@identity_cli.command("enroll-owner")
def identity_enroll_owner() -> None:
    """Optional: set a username and passphrase so this project can require sign-in."""
    from dagger.db import DatabaseManager
    from dagger.identity import LocalIdentityStore

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        typer.echo("Owner enrollment requires an interactive terminal.", err=True)
        raise typer.Exit(2)
    if typer.prompt("Type ENROLL FIRST PROJECT OWNER to continue") != "ENROLL FIRST PROJECT OWNER":
        typer.echo("Owner enrollment cancelled.", err=True)
        raise typer.Exit(1)
    username = typer.prompt("Owner username").strip()
    display_name = typer.prompt("Owner display name").strip()
    password = typer.prompt("Owner passphrase", hide_input=True, confirmation_prompt=True)
    project = paths.resolve_project()
    db = DatabaseManager(paths.project_state_dir(project) / "dagger.sqlite3")

    async def enroll() -> str:
        await db.initialize()
        try:
            principal = await LocalIdentityStore(db).enroll_first_owner(
                username, display_name, password
            )
            return principal.principal_id
        finally:
            await db.close()

    try:
        principal_id = asyncio.run(enroll())
    except ValueError as exc:
        typer.echo(f"Owner enrollment failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Project Owner enrolled: {username} ({principal_id})")
    if (paths.project_state_dir(project) / "local-trust.json").exists():
        typer.echo("Local trust is still on. Run `dagger identity local-trust disable` to require sign-in.")


_PROVIDER_CLIS = ("claude", "codex", "agy", "copilot")


@app.command()
def setup(
    check: bool = typer.Option(False, "--check", help="Report what is ready without changing anything."),
) -> None:
    """Guided first run: check tools and build the UI."""
    missing = [tool for tool in ("git", "uv", "node", "npm") if shutil.which(tool) is None]
    for tool in ("git", "uv", "node", "npm"):
        typer.echo(f"{tool:8} {'MISSING' if tool in missing else 'found'}")
    providers = [name for name in _PROVIDER_CLIS if resolve_cli_executable(name)]
    for name in _PROVIDER_CLIS:
        typer.echo(f"{name:8} {'found' if name in providers else 'not installed'}")
    if not providers:
        typer.echo("No provider CLI found. Install and sign in to at least one, or run a local model.")

    frontend = paths.install_root() / "frontend"
    built = (paths.frontend_dist_dir() / "index.html").is_file()
    typer.echo(f"UI       {'built' if built else 'not built'}")

    project = paths.resolve_project()
    database = paths.project_state_dir(project) / "dagger.sqlite3"
    try:
        enrolled = bool(_instance_owners(database))
    except sqlite3.Error as exc:
        typer.echo(f"Cannot read {database}: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"project  {project}")
    typer.echo(f"owner    {'enrolled' if enrolled else 'not enrolled; a local owner is created on first start'}")

    if check:
        raise typer.Exit(1 if missing else 0)
    if missing:
        typer.echo(f"Install {', '.join(missing)} and run `dagger setup` again.", err=True)
        raise typer.Exit(1)

    if not built and typer.confirm("Build the UI now?", default=True):
        npm = shutil.which("npm")
        for command in ([npm, "ci"], [npm, "run", "build"]):
            if subprocess.run(command, cwd=frontend).returncode != 0:
                typer.echo("UI build failed; see the npm output above.", err=True)
                raise typer.Exit(1)

    typer.echo(
        "\nNext: run `dagger`, then in Project Overview -> Trusted provider execution select the "
        "providers you trust. `dagger doctor` checks the installation."
    )


async def _refresh() -> None:
    from dagger.agents.generator import AgentGenerator
    from dagger.db import DatabaseManager

    project = paths.resolve_project()
    data = paths.project_state_dir(project)
    data.mkdir(parents=True, exist_ok=True)
    db = DatabaseManager(data / "dagger.sqlite3")
    await db.initialize()
    generator = AgentGenerator(
        db, export_dir=paths.writable_containers_dir(project), job_store_path=data / "scheduler.sqlite3"
    )
    try:
        containers = await generator.refresh_catalog()
        typer.echo("ID\tNAME\tPROVIDER\tACTIVE")
        for item in containers:
            typer.echo(f"{item.container_id}\t{item.name}\t{item.provider}\t{item.active}")
    finally:
        await generator.aclose()
        await db.close()


@app.command()
def refresh() -> None:
    """Refresh the agent and capability catalog."""
    asyncio.run(_refresh())


async def _discover(provider: str) -> None:
    from dagger.agents.generator import AgentGenerator
    from dagger.db import DatabaseManager
    from dagger.providers.discovery import SERVICE_PROVIDER_BY_ID

    pid = provider.strip().lower()
    if pid not in SERVICE_PROVIDER_BY_ID:
        raise typer.BadParameter(f"Unknown provider: {provider}")
    project = paths.resolve_project()
    async with DatabaseManager(paths.project_state_dir(project) / "dagger.sqlite3") as db:
        generator = AgentGenerator(db, export_dir=paths.writable_containers_dir(project))
        try:
            result = await generator.refresh_provider(pid)
            typer.echo(result.model_dump_json())
        finally:
            await generator.aclose()


@app.command()
def discover(provider: str) -> None:
    """Probe one provider, save its catalog and print the discovery result."""
    asyncio.run(_discover(provider))


async def _roles(role: str | None, provider: str | None, model: str | None) -> None:
    from dagger.db import DatabaseManager

    async with DatabaseManager(paths.project_state_dir(paths.resolve_project()) / "dagger.sqlite3") as db:
        if role is None and provider is None and model is None:
            typer.echo(json.dumps(await db.list_role_assignments()))
            return
        if not role or not provider or not model:
            raise typer.BadParameter("Supply ROLE PROVIDER MODEL together")
        try:
            typer.echo(json.dumps(await db.set_role_assignment(role, provider, model)))
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc


@app.command()
def roles(
    role: str | None = typer.Argument(None),
    provider: str | None = typer.Argument(None),
    model: str | None = typer.Argument(None),
) -> None:
    """List assignments or set ROLE PROVIDER MODEL using a discovered LLM."""
    asyncio.run(_roles(role, provider, model))


async def _run(goal: str, task_id: str | None = None) -> None:
    from uuid import uuid4

    from dagger.schema import KanbanTask
    from dagger.server import create_app

    application = create_app()
    async with application.router.lifespan_context(application):
        run_id = str(uuid4())
        if task_id:
            projects_store = getattr(application.state.db, "projects", None)
            if projects_store is not None:
                authorized, reason = await projects_store.is_task_development_authorized(task_id)
                if not authorized:
                    typer.echo(f"Error: {reason or 'Development execution is not authorized'}", err=True)
                    raise typer.Exit(1)
            task = await application.state.db.get_task(task_id)
            if task is None:
                typer.echo(f"Error: Task {task_id} not found", err=True)
                raise typer.Exit(1)
        else:
            task = KanbanTask(title=goal, description=goal, status="Running", run_id=run_id)
            await application.state.db.upsert_task(task)
        try:
            state = await application.state.orchestrator.start(run_id, goal, kanban_id=task.task_id)
        except PermissionError as exc:
            typer.echo(f"Error: {exc}", err=True)
            raise typer.Exit(1) from exc
        typer.echo(json.dumps({"task_id": task.task_id, "run_id": run_id, "state": state}, default=str))


@app.command()
def run(
    goal: str = typer.Argument(..., help="Goal to execute."),
    task_id: str | None = typer.Option(None, "--task-id", help="Existing task ID to execute."),
) -> None:
    """Create and start a Kanban task for the current repository."""
    asyncio.run(_run(goal, task_id=task_id) if task_id is not None else _run(goal))


async def _doctor(live: bool, as_json: bool) -> None:
    from dagger.db import DatabaseManager
    from dagger.diagnostics import run_system_assessment

    project = paths.resolve_project()
    data = paths.project_state_dir(project)
    data.mkdir(parents=True, exist_ok=True)
    db = DatabaseManager(data / "dagger.sqlite3")
    await db.initialize()
    try:
        report = await run_system_assessment(project, db, live_probes=live)
    finally:
        await db.close()

    if as_json:
        typer.echo(report.model_dump_json(indent=2))
        return

    typer.echo(f"DAGGER Doctor: {report.overall_status.upper()}")
    typer.echo(f"Summary: {report.summary}")
    typer.echo("Providers:")
    for p in report.providers:
        typer.echo(
            f"  - {p.provider}: bin={p.binary_available} auth={p.auth_ok} "
            f"isolated={p.oauth_isolated} probe={p.probe_status}"
        )
    typer.echo("Agent Provisioning:")
    for ap in report.agent_provisioning:
        typer.echo(
            f"  - {ap.profile}: {'PASS' if ap.ok else 'FAIL'} "
            f"(model={ap.model_resolved}, read_only={ap.read_only_enforced}, cleanup={ap.cleanup_ok})"
        )
    typer.echo("Control Plane:")
    for cp in report.control_plane:
        typer.echo(f"  - {cp.component}: {'PASS' if cp.ok else 'FAIL'} ({cp.detail})")
    typer.echo("Invariants:")
    for inv in report.invariants:
        typer.echo(f"  - {inv.name}: {'PASS' if inv.ok else 'FAIL'} ({inv.detail})")


@app.command()
def doctor(
    live: bool = typer.Option(False, "--live", help="Run bounded read-only round-trip probes against active providers."),
    as_json: bool = typer.Option(False, "--json", help="Output the full assessment report as JSON."),
) -> None:
    """Run DAGGER system health and architectural invariant diagnostics."""
    asyncio.run(_doctor(live=live, as_json=as_json))


if __name__ == "__main__":
    app()
