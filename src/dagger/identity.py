"""Local human and agent identity primitives for project-scoped authorization."""

from __future__ import annotations

import asyncio
import hashlib
import tempfile
import os
import json
import hmac
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import uuid4

import aiosqlite

_PASSWORD_ITERATIONS = 600_000
_SESSION_LIFETIME = timedelta(hours=8)
_USERNAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._@+-]{1,63}$")
PROJECT_ROLES = {
    "project_owner",
    "administrator",
    "project_contributor",
    "orchestrator_agent",
    "project_manager_agent",
    "development_agent",
    "assurance_reviewer",
    "auditor",
}


@dataclass(frozen=True)
class Principal:
    principal_id: str
    kind: Literal["human", "agent", "service"]
    display_name: str
    username: str | None = None
    instance_owner: bool = False


def _password_digest(password: str, salt: bytes | None = None) -> str:
    actual_salt = salt or secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), actual_salt, _PASSWORD_ITERATIONS
    )
    return f"pbkdf2_sha256${_PASSWORD_ITERATIONS}${actual_salt.hex()}${derived.hex()}"


def _verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, rounds, salt_hex, digest_hex = encoded.split("$")
        if algorithm != "pbkdf2_sha256" or int(rounds) != _PASSWORD_ITERATIONS:
            return False
        candidate = _password_digest(password, bytes.fromhex(salt_hex)).split("$")[-1]
    except (ValueError, UnicodeError):
        return False
    return hmac.compare_digest(candidate, digest_hex)


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _principal_from_row(row: Any) -> Principal:
    return Principal(
        principal_id=row[0],
        kind=row[1],
        display_name=row[2],
        username=row[3],
        instance_owner=bool(row[4]),
    )


def write_local_trust(data_dir: Path, owner_id: str) -> None:
    """Atomically record the owner that local clients act as without signing in."""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=data_dir, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump({"owner_id": owner_id}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, data_dir / "local-trust.json")
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


class LocalIdentityStore:
    def __init__(self, db: Any) -> None:
        self.db = db

    async def _conn(self) -> aiosqlite.Connection:
        return await self.db._get_connection()

    async def owner_enrollment_required(self) -> bool:
        rows = await self.db._read(
            "SELECT 1 FROM identity_principals WHERE kind = 'human' "
            "AND instance_owner = 1 AND disabled_at IS NULL LIMIT 1"
        )
        return not rows

    async def active_instance_owner(self, principal_id: str | None = None) -> Principal | None:
        conn = await self._conn()
        async with conn.execute(
            "SELECT principal_id, kind, display_name, username, instance_owner "
            "FROM identity_principals WHERE kind = 'human' AND instance_owner = 1 "
            "AND disabled_at IS NULL AND (? IS NULL OR principal_id = ?)",
            (principal_id, principal_id),
        ) as cursor:
            rows = await cursor.fetchall()
        if len(rows) != 1:
            return None
        return _principal_from_row(rows[0])

    async def provision_local_owner(self) -> Principal | None:
        """Create a passwordless owner when none exists, so a personal machine needs no enrollment.

        It cannot sign in; it is reachable only through local trust until
        `enroll_first_owner` gives it a username and passphrase.
        """
        principal_id = str(uuid4())
        now = datetime.now(timezone.utc).isoformat()
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = await conn.execute(
                    "SELECT 1 FROM identity_principals WHERE kind = 'human' "
                    "AND instance_owner = 1 AND disabled_at IS NULL LIMIT 1"
                )
                if await cursor.fetchone():
                    await conn.rollback()
                    return None
                await conn.execute(
                    "INSERT INTO identity_principals "
                    "(principal_id, kind, username, display_name, password_digest, instance_owner, created_at) "
                    "VALUES (?, 'human', NULL, 'Local Owner', NULL, 1, ?)",
                    (principal_id, now),
                )
                await conn.execute(
                    "INSERT INTO identity_audit_events "
                    "(event_id, actor_id, event_type, subject_id, created_at, details) "
                    "VALUES (?, ?, 'LOCAL_OWNER_PROVISIONED', ?, ?, '{}')",
                    (str(uuid4()), principal_id, principal_id, now),
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return Principal(principal_id, "human", "Local Owner", None, True)

    async def enroll_first_owner(
        self, username: str, display_name: str, password: str
    ) -> Principal:
        username = username.strip().casefold()
        if not _USERNAME.fullmatch(username):
            raise ValueError("Username must be 2-64 letters, numbers, or . _ @ + -")
        if len(password) < 14:
            raise ValueError("Owner passphrase must contain at least 14 characters")
        if not display_name.strip() or len(display_name.strip()) > 120:
            raise ValueError("Display name must contain 1-120 characters")
        password_digest = await asyncio.to_thread(_password_digest, password)
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = await conn.execute(
                    "SELECT principal_id, password_digest FROM identity_principals WHERE kind = 'human' "
                    "AND instance_owner = 1 AND disabled_at IS NULL LIMIT 1"
                )
                existing = await cursor.fetchone()
                if existing and existing[1]:
                    raise ValueError("A Project Owner is already enrolled")
                if existing:
                    # Claim the automatic local owner, keeping its project memberships.
                    principal_id = existing[0]
                    await conn.execute(
                        "UPDATE identity_principals SET username = ?, display_name = ?, "
                        "password_digest = ? WHERE principal_id = ?",
                        (username, display_name.strip(), password_digest, principal_id),
                    )
                else:
                    principal_id = str(uuid4())
                    await conn.execute(
                        "INSERT INTO identity_principals "
                        "(principal_id, kind, username, display_name, password_digest, instance_owner, created_at) "
                        "VALUES (?, 'human', ?, ?, ?, 1, ?)",
                        (
                            principal_id, username, display_name.strip(),
                            password_digest, datetime.now(timezone.utc).isoformat(),
                        ),
                    )
                await conn.execute(
                    "INSERT INTO identity_audit_events "
                    "(event_id, actor_id, event_type, subject_id, created_at, details) "
                    "VALUES (?, ?, 'OWNER_ENROLLED', ?, ?, '{}')",
                    (str(uuid4()), principal_id, principal_id, datetime.now(timezone.utc).isoformat()),
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return Principal(principal_id, "human", display_name.strip(), username, True)

    async def login(self, username: str, password: str) -> tuple[str, Principal] | None:
        conn = await self._conn()
        normalized = username.strip().casefold()
        async with conn.execute(
            "SELECT principal_id, kind, display_name, username, instance_owner, password_digest "
            "FROM identity_principals WHERE username = ? AND disabled_at IS NULL",
            (normalized,),
        ) as cursor:
            row = await cursor.fetchone()
        # Keep the no-account and incorrect-password paths indistinguishable.
        valid = (
            row is not None
            and row[1] == "human"
            and bool(row[5])
            and await asyncio.to_thread(_verify_password, password, row[5])
        )
        if not valid:
            await asyncio.to_thread(
                hashlib.pbkdf2_hmac,
                "sha256",
                password.encode("utf-8"),
                b"dagger-login-padding",
                _PASSWORD_ITERATIONS,
            )
            return None
        token = secrets.token_urlsafe(32)
        principal = _principal_from_row(row)
        now = datetime.now(timezone.utc)
        await self.db._write(
            "INSERT INTO identity_sessions "
            "(session_digest, principal_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (
                _token_digest(token), principal.principal_id, now.isoformat(),
                (now + _SESSION_LIFETIME).isoformat(),
            ),
        )
        await self._audit(principal.principal_id, "HUMAN_SESSION_CREATED", principal.principal_id)
        return token, principal

    async def authenticate_session(self, token: str | None) -> Principal | None:
        if not token:
            return None
        conn = await self._conn()
        async with conn.execute(
            "SELECT p.principal_id, p.kind, p.display_name, p.username, p.instance_owner "
            "FROM identity_sessions s JOIN identity_principals p ON p.principal_id = s.principal_id "
            "WHERE s.session_digest = ? AND s.revoked_at IS NULL AND p.disabled_at IS NULL "
            "AND s.expires_at > ?",
            (_token_digest(token), datetime.now(timezone.utc).isoformat()),
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            return None
        return Principal(row[0], row[1], row[2], row[3], bool(row[4]))

    async def logout(self, token: str | None) -> None:
        if not token:
            return
        conn = await self._conn()
        await self.db._write(
            "UPDATE identity_sessions SET revoked_at = ? WHERE session_digest = ? AND revoked_at IS NULL",
            (datetime.now(timezone.utc).isoformat(), _token_digest(token)),
        )

    async def issue_agent_credential(
        self, project_id: str, role: str, display_name: str, actor: Principal
    ) -> str:
        if actor.kind != "human" or role not in {
            "orchestrator_agent", "project_manager_agent", "development_agent",
            "assurance_reviewer", "auditor",
        }:
            raise ValueError("A human Project Owner or Administrator must issue a supported agent credential")
        if not await self.authorize(actor, project_id, "membership_admin"):
            raise PermissionError("Project Owner or Administrator authority is required")
        if not display_name.strip() or len(display_name.strip()) > 120:
            raise ValueError("Agent name must contain 1-120 characters")
        credential = f"dga_{secrets.token_urlsafe(32)}"
        principal_id = str(uuid4())
        conn = await self._conn()
        now = datetime.now(timezone.utc).isoformat()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                await conn.execute(
                    "INSERT INTO identity_principals "
                    "(principal_id, kind, display_name, instance_owner, created_at) "
                    "VALUES (?, 'agent', ?, 0, ?)",
                    (principal_id, display_name.strip(), now),
                )
                await conn.execute(
                    "INSERT INTO identity_credentials "
                    "(credential_id, principal_id, credential_type, secret_digest, created_at, expires_at) "
                    "VALUES (?, ?, 'agent_api', ?, ?, ?)",
                    (
                        str(uuid4()), principal_id, _token_digest(credential), now,
                        (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
                    ),
                )
                await conn.execute(
                    "INSERT INTO project_memberships "
                    "(project_id, principal_id, role, granted_by, created_at) VALUES (?, ?, ?, ?, ?)",
                    (project_id, principal_id, role, actor.principal_id, now),
                )
                await conn.execute(
                    "INSERT INTO identity_audit_events "
                    "(event_id, actor_id, event_type, subject_id, project_id, created_at, details) "
                    "VALUES (?, ?, 'AGENT_CREDENTIAL_ISSUED', ?, ?, ?, ?)",
                    (str(uuid4()), actor.principal_id, principal_id, project_id, now, f'{{"role":"{role}"}}'),
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return credential

    async def create_human_invitation(
        self, project_id: str, username: str, display_name: str, role: str, actor: Principal
    ) -> str:
        normalized = username.strip().casefold()
        if not _USERNAME.fullmatch(normalized):
            raise ValueError("Username must be 2-64 letters, numbers, or . _ @ + -")
        if role not in PROJECT_ROLES:
            raise ValueError("Unknown project role")
        if not display_name.strip() or len(display_name.strip()) > 120:
            raise ValueError("Display name must contain 1-120 characters")
        if actor.kind != "human" or not await self.authorize(actor, project_id, "membership_admin"):
            raise PermissionError("Project Owner or Administrator authority is required")
        invitation = f"dgi_{secrets.token_urlsafe(32)}"
        now = datetime.now(timezone.utc)
        await self.db._write(
            "INSERT INTO identity_invitations "
            "(invite_digest, project_id, username, display_name, role, invited_by, created_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _token_digest(invitation), project_id, normalized, display_name.strip(), role,
                actor.principal_id, now.isoformat(), (now + timedelta(days=7)).isoformat(),
            ),
        )
        await self._audit(actor.principal_id, "MEMBER_INVITATION_CREATED", project_id)
        return invitation

    async def accept_human_invitation(
        self, invitation: str, password: str
    ) -> tuple[str, Principal] | None:
        if len(password) < 14:
            raise ValueError("Passphrase must contain at least 14 characters")
        password_digest = await asyncio.to_thread(_password_digest, password)
        conn = await self._conn()
        now = datetime.now(timezone.utc)
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = await conn.execute(
                    "SELECT project_id, username, display_name, role FROM identity_invitations "
                    "WHERE invite_digest = ? AND accepted_at IS NULL AND expires_at > ?",
                    (_token_digest(invitation), now.isoformat()),
                )
                invite = await cursor.fetchone()
                if invite is None:
                    await conn.rollback()
                    return None
                cursor = await conn.execute(
                    "SELECT 1 FROM identity_principals WHERE username = ?",
                    (invite[1],),
                )
                if await cursor.fetchone() is not None:
                    await conn.rollback()
                    return None
                principal_id = str(uuid4())
                await conn.execute(
                    "INSERT INTO identity_principals "
                    "(principal_id, kind, username, display_name, password_digest, instance_owner, created_at) "
                    "VALUES (?, 'human', ?, ?, ?, 0, ?)",
                    (principal_id, invite[1], invite[2], password_digest, now.isoformat()),
                )
                await conn.execute(
                    "INSERT INTO project_memberships "
                    "(project_id, principal_id, role, granted_by, created_at) VALUES (?, ?, ?, "
                    "(SELECT invited_by FROM identity_invitations WHERE invite_digest = ?), ?)",
                    (invite[0], principal_id, invite[3], _token_digest(invitation), now.isoformat()),
                )
                await conn.execute(
                    "UPDATE identity_invitations SET accepted_at = ? "
                    "WHERE invite_digest = ? AND accepted_at IS NULL",
                    (now.isoformat(), _token_digest(invitation)),
                )
                session_token = secrets.token_urlsafe(32)
                await conn.execute(
                    "INSERT INTO identity_sessions "
                    "(session_digest, principal_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                    (
                        _token_digest(session_token), principal_id, now.isoformat(),
                        (now + _SESSION_LIFETIME).isoformat(),
                    ),
                )
                await conn.execute(
                    "INSERT INTO identity_audit_events "
                    "(event_id, actor_id, event_type, subject_id, project_id, created_at, details) "
                    "VALUES (?, ?, 'MEMBER_INVITATION_ACCEPTED', ?, ?, ?, ?)",
                    (
                        str(uuid4()), principal_id, principal_id, invite[0], now.isoformat(),
                        f'{{"role":"{invite[3]}"}}',
                    ),
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        return session_token, Principal(principal_id, "human", invite[2], invite[1], False)

    async def authenticate_agent(self, token: str | None) -> Principal | None:
        if not token or not token.startswith("dga_"):
            return None
        conn = await self._conn()
        async with conn.execute(
            "SELECT p.principal_id, p.kind, p.display_name, p.username, p.instance_owner "
            "FROM identity_credentials c JOIN identity_principals p ON p.principal_id = c.principal_id "
            "WHERE c.credential_type = 'agent_api' AND c.secret_digest = ? "
            "AND c.revoked_at IS NULL AND c.expires_at > ? AND p.disabled_at IS NULL",
            (_token_digest(token), datetime.now(timezone.utc).isoformat()),
        ) as cursor:
            row = await cursor.fetchone()
        return _principal_from_row(row) if row else None

    async def revoke_project_membership(
        self, project_id: str, principal_id: str, actor: Principal
    ) -> None:
        if not await self.authorize(actor, project_id, "membership_admin"):
            raise PermissionError("Project Owner or Administrator authority is required")
        conn = await self._conn()
        now = datetime.now(timezone.utc).isoformat()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = await conn.execute(
                    "SELECT role FROM project_memberships WHERE project_id = ? AND principal_id = ?",
                    (project_id, principal_id),
                )
                target = await cursor.fetchone()
                if target is None:
                    raise ValueError("Project membership not found")
                if target[0] == "project_owner":
                    cursor = await conn.execute(
                        "SELECT COUNT(*) FROM project_memberships "
                        "WHERE project_id = ? AND role = 'project_owner'",
                        (project_id,),
                    )
                    if (await cursor.fetchone())[0] <= 1:
                        raise ValueError("The last Project Owner cannot be removed")
                await conn.execute(
                    "DELETE FROM project_memberships WHERE project_id = ? AND principal_id = ?",
                    (project_id, principal_id),
                )
                await conn.execute(
                    "UPDATE identity_credentials SET revoked_at = ? WHERE principal_id = ? "
                    "AND credential_type = 'agent_api' AND revoked_at IS NULL",
                    (now, principal_id),
                )
                await conn.execute(
                    "INSERT INTO identity_audit_events "
                    "(event_id, actor_id, event_type, subject_id, project_id, created_at, details) "
                    "VALUES (?, ?, 'PROJECT_MEMBERSHIP_REVOKED', ?, ?, ?, '{}')",
                    (str(uuid4()), actor.principal_id, principal_id, project_id, now),
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise

    async def authorize(self, actor: Principal | None, project_id: str, action: str) -> bool:
        if actor is None or actor.kind == "service":
            return False
        conn = await self._conn()
        async with conn.execute(
            "SELECT role FROM project_memberships WHERE project_id = ? AND principal_id = ?",
            (project_id, actor.principal_id),
        ) as cursor:
            row = await cursor.fetchone()
        role = row[0] if row else None
        human_governors = actor.kind == "human" and role in {"project_owner", "administrator"}
        role_allowlist = {
            "read": PROJECT_ROLES,
            "contribute": {"project_owner", "administrator", "project_contributor"},
            "planning": {"project_owner", "administrator", "project_contributor", "project_manager_agent"},
            "review": {"project_owner", "administrator", "project_contributor", "assurance_reviewer"},
            "governance": {"project_owner", "administrator"},
            "membership_admin": {"project_owner", "administrator"},
            "assurance_reduction": {"project_owner"},
            "financial_authorization": {"project_owner"},
        }
        if action in {"assurance_reduction", "financial_authorization"}:
            return actor.kind == "human" and role == "project_owner"
        if action in {"governance", "membership_admin"}:
            return human_governors
        return role in role_allowlist.get(action, set())

    async def grant_membership(
        self, project_id: str, principal_id: str, role: str, actor: Principal
    ) -> None:
        if role not in PROJECT_ROLES:
            raise ValueError("Unknown project role")
        if not await self.authorize(actor, project_id, "membership_admin"):
            raise PermissionError("Project Owner or Administrator authority is required")
        conn = await self._conn()
        now = datetime.now(timezone.utc).isoformat()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                await conn.execute(
                    "INSERT INTO project_memberships "
                    "(project_id, principal_id, role, granted_by, created_at) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(project_id, principal_id) DO UPDATE SET role=excluded.role, "
                    "granted_by=excluded.granted_by, created_at=excluded.created_at",
                    (project_id, principal_id, role, actor.principal_id, now),
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise

    async def project_ids_for(self, actor: Principal) -> list[str]:
        conn = await self._conn()
        async with conn.execute(
            "SELECT project_id FROM project_memberships WHERE principal_id = ? ORDER BY project_id",
            (actor.principal_id,),
        ) as cursor:
            return [row[0] for row in await cursor.fetchall()]

    async def attach_new_project_owner(self, project_id: str, actor: Principal) -> None:
        if actor.kind != "human" or not actor.instance_owner:
            raise PermissionError("An enrolled human Project Owner must create projects")
        conn = await self._conn()
        now = datetime.now(timezone.utc).isoformat()
        await self.db._write(
            "INSERT INTO project_memberships "
            "(project_id, principal_id, role, granted_by, created_at) VALUES (?, ?, 'project_owner', ?, ?)",
            (project_id, actor.principal_id, actor.principal_id, now),
        )

    async def attach_existing_project_owner(self, project_id: str, actor: Principal) -> None:
        if actor.kind != "human" or not actor.instance_owner:
            raise PermissionError("An enrolled human Project Owner is required")
        conn = await self._conn()
        async with self.db._lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = await conn.execute(
                    "SELECT 1 FROM projects WHERE project_id = ?", (project_id,)
                )
                if await cursor.fetchone() is None:
                    raise ValueError("Project not found")
                now = datetime.now(timezone.utc).isoformat()
                await conn.execute(
                    "INSERT OR IGNORE INTO project_memberships "
                    "(project_id, principal_id, role, granted_by, created_at) "
                    "VALUES (?, ?, 'project_owner', ?, ?)",
                    (project_id, actor.principal_id, actor.principal_id, now),
                )
                await conn.execute(
                    "INSERT INTO identity_audit_events "
                    "(event_id, actor_id, event_type, subject_id, project_id, created_at, details) "
                    "VALUES (?, ?, 'EXISTING_PROJECT_OWNER_ATTACHED', ?, ?, ?, '{}')",
                    (str(uuid4()), actor.principal_id, actor.principal_id, project_id, now),
                )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise

    async def _audit(self, actor_id: str, event_type: str, subject_id: str) -> None:
        conn = await self._conn()
        await self.db._write(
            "INSERT INTO identity_audit_events "
            "(event_id, actor_id, event_type, subject_id, created_at, details) VALUES (?, ?, ?, ?, ?, '{}')",
            (str(uuid4()), actor_id, event_type, subject_id, datetime.now(timezone.utc).isoformat()),
        )
