"""Shared isolated database and provider fixtures."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import ipaddress
import os
from pathlib import Path
import socket
import subprocess
import warnings

import pytest
import pytest_asyncio

from dagger.db import DatabaseManager
from dagger.identity import LocalIdentityStore, Principal
from dagger.providers.discovery import CLI_PROBE_STRIPPED_ENV

# tiktoken downloads its encoding on first use. Fetch it once here, before the
# per-test network guard, so a clean machine does not fail teardown.
try:
    import tiktoken

    tiktoken.get_encoding("cl100k_base")
except Exception as exc:  # offline or not installed: estimate_tokens has its own fallback
    warnings.warn(f"tiktoken encoding unavailable: {exc}", stacklevel=1)

_BLOCKED_LOOPBACK_ATTEMPTS = []


def _run_test_coroutine(coroutine):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, coroutine).result()


@pytest.fixture
def login_as_test_owner():
    def authenticate(client, app, *, project_ids=()):
        db_path = app.state.db.path

        async def prepare_owner():
            db = DatabaseManager(db_path, seed_path=False)
            await db.initialize()
            try:
                identities = LocalIdentityStore(db)
                if await identities.owner_enrollment_required():
                    await identities.enroll_first_owner(
                        "test-owner", "Test Owner", "test-owner-passphrase"
                    )
            finally:
                await db.close()

        _run_test_coroutine(prepare_owner())
        response = client.post(
            "/api/auth/login",
            headers={"Origin": "http://testserver"},
            json={"username": "test-owner", "password": "test-owner-passphrase"},
        )
        assert response.status_code == 200, response.text
        identity = response.json()["identity"]

        if project_ids:
            async def attach_projects():
                db = DatabaseManager(db_path, seed_path=False)
                await db.initialize()
                try:
                    principal = Principal(
                        identity["id"], identity["kind"], identity["display_name"],
                        identity["username"], identity["instance_owner"],
                    )
                    identities = LocalIdentityStore(db)
                    for project_id in project_ids:
                        await identities.attach_existing_project_owner(project_id, principal)
                finally:
                    await db.close()

            _run_test_coroutine(attach_projects())
        return identity["id"]

    return authenticate


def pytest_addoption(parser):
    parser.addoption(
        "--run-live-providers", action="store_true", default=False,
        help="Permit explicitly marked live_provider integration tests to use real providers.",
    )


def pytest_collection_modifyitems(config, items):
    if not config.getoption("--run-live-providers"):
        skip = pytest.mark.skip(reason="live provider tests require --run-live-providers")
        for item in items:
            if item.get_closest_marker("live_provider"):
                item.add_marker(skip)


def pytest_terminal_summary(terminalreporter):
    if _BLOCKED_LOOPBACK_ATTEMPTS:
        terminalreporter.write_line(
            "Provider isolation blocked loopback connections in "
            f"{len(_BLOCKED_LOOPBACK_ATTEMPTS)} tests "
            f"({sum(count for _, count in _BLOCKED_LOOPBACK_ATTEMPTS)} attempts)."
        )


@pytest.fixture(autouse=True)
def isolate_provider_access(request, tmp_path, monkeypatch):
    if request.node.get_closest_marker("live_provider") and request.config.getoption("--run-live-providers"):
        yield None
        return

    home = tmp_path / "isolated-provider-home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("NVM_DIR", str(home / ".nvm"))
    monkeypatch.delenv("NVM_BIN", raising=False)
    monkeypatch.setenv("DAGGER_CREDENTIALS_FILE", str(tmp_path / "provider-credentials.env"))
    for key in CLI_PROBE_STRIPPED_ENV:
        monkeypatch.delenv(key, raising=False)
    for key in ("GOOGLE_GENAI_USE_GCA", "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_APPLICATION_CREDENTIALS"):
        monkeypatch.delenv(key, raising=False)
    for provider in ("AGY", "CLAUDE", "CODEX", "COPILOT", "GEMINI"):
        monkeypatch.delenv(f"DAGGER_{provider}_EXECUTABLE", raising=False)

    async def unavailable_probe(*args, **kwargs):
        return False, None, "", "Provider probes are disabled in automated tests"

    monkeypatch.setattr("dagger.providers.discovery._run_cli_probe", unavailable_probe)
    original_popen = subprocess.Popen
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_getaddrinfo = socket.getaddrinfo
    blocked = []
    blocked_loopback = []

    def checked_popen(args, *popen_args, **kwargs):
        executable = kwargs.get("executable") or (args[0] if isinstance(args, (list, tuple)) else args)
        name = os.path.basename(os.fsdecode(executable))
        if name in {"agy", "claude", "codex", "copilot", "gemini", "gh", "ollama"}:
            env = kwargs.get("env") or os.environ
            candidates = [Path(executable)] if os.path.dirname(executable) else [
                Path(directory) / executable for directory in os.get_exec_path(env)
            ]
            found = next((path for path in candidates if path.is_file() and os.access(path, os.X_OK)), None)
            resolved = found.resolve() if found else Path(executable)
            if resolved.is_file() and not resolved.is_relative_to(tmp_path.resolve()):
                blocked.append(f"provider executable: {name}")
                raise OSError(f"Real provider executable blocked in automated test: {name}")
        return original_popen(args, *popen_args, **kwargs)

    def check_address(address):
        if not isinstance(address, tuple):
            return
        host = address[0]
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host == "localhost"
        if not loopback:
            blocked.append("non-loopback network connection")
            raise OSError("Non-loopback network access blocked in automated test")

    def checked_connect(sock, address):
        check_address(address)
        if isinstance(address, tuple):
            blocked_loopback.append(address)
            raise OSError("Loopback connections are disabled in automated tests")
        return original_connect(sock, address)

    def checked_connect_ex(sock, address):
        check_address(address)
        if isinstance(address, tuple):
            blocked_loopback.append(address)
            raise OSError("Loopback connections are disabled in automated tests")
        return original_connect_ex(sock, address)

    def checked_getaddrinfo(host, *args, **kwargs):
        if host is not None:
            check_address((host, 0))
        return original_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", checked_popen)
    monkeypatch.setattr(socket.socket, "connect", checked_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", checked_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", checked_getaddrinfo)
    yield blocked
    if blocked_loopback:
        _BLOCKED_LOOPBACK_ATTEMPTS.append((request.node.nodeid, len(blocked_loopback)))
    assert not blocked, f"Unexpected real provider or network attempts: {blocked}"


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "dagger.db"


@pytest_asyncio.fixture
async def db(db_path):
    async with DatabaseManager(db_path, seed_path=False) as database:
        yield database


@pytest.fixture(autouse=True)
def isolated_dagger_home(tmp_path, monkeypatch):
    """Keep tests from reading or writing the real ~/.dagger (shared catalog, project state)."""
    home = tmp_path / "dagger-home"
    monkeypatch.setenv("DAGGER_HOME", str(home))
    monkeypatch.delenv("DAGGER_PROJECT", raising=False)
    monkeypatch.delenv("DAGGER_CONTAINERS_DIR", raising=False)
    return home
