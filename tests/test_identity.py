import pytest
from fastapi.testclient import TestClient

from dagger.db import DatabaseManager
from dagger.identity import LocalIdentityStore
from dagger.server import create_app


@pytest.mark.asyncio
async def test_owner_enrollment_is_one_time_and_session_can_be_revoked():
    async with DatabaseManager(":memory:", seed_path=False) as db:
        identities = LocalIdentityStore(db)
        assert await identities.owner_enrollment_required()

        owner = await identities.enroll_first_owner(
            "owner@example.test", "Test Owner", "a sufficiently long passphrase"
        )
        assert not await identities.owner_enrollment_required()
        assert owner.kind == "human"
        assert owner.instance_owner

        session = await identities.login(
            "OWNER@example.test", "a sufficiently long passphrase"
        )
        assert session is not None
        token, authenticated_owner = session
        assert authenticated_owner.principal_id == owner.principal_id
        assert await identities.authenticate_session(token) == owner

        await identities.logout(token)
        assert await identities.authenticate_session(token) is None
        with pytest.raises(ValueError, match="already enrolled"):
            await identities.enroll_first_owner(
                "second-owner", "Second Owner", "another sufficiently long passphrase"
            )


@pytest.mark.asyncio
async def test_agent_credentials_are_project_scoped_and_cannot_govern():
    async with DatabaseManager(":memory:", seed_path=False) as db:
        identities = LocalIdentityStore(db)
        owner = await identities.enroll_first_owner(
            "owner", "Test Owner", "a sufficiently long passphrase"
        )
        await identities.attach_new_project_owner("project-a", owner)
        credential = await identities.issue_agent_credential(
            "project-a", "assurance_reviewer", "Review Agent", owner
        )
        agent = await identities.authenticate_agent(credential)

        assert agent is not None
        assert agent.kind == "agent"
        assert await identities.authorize(agent, "project-a", "review")
        assert not await identities.authorize(agent, "project-a", "governance")
        assert not await identities.authorize(agent, "project-b", "read")
        assert not await identities.authorize(None, "project-a", "read")
        await identities.revoke_project_membership(
            "project-a", agent.principal_id, owner
        )
        assert await identities.authenticate_agent(credential) is None


@pytest.mark.asyncio
async def test_human_invitation_sets_credentials_once_and_grants_only_its_project():
    async with DatabaseManager(":memory:", seed_path=False) as db:
        identities = LocalIdentityStore(db)
        owner = await identities.enroll_first_owner(
            "owner", "Test Owner", "a sufficiently long passphrase"
        )
        await identities.attach_new_project_owner("project-a", owner)
        invitation = await identities.create_human_invitation(
            "project-a", "contributor", "Project Contributor", "project_contributor", owner
        )
        accepted = await identities.accept_human_invitation(
            invitation, "another sufficiently long passphrase"
        )

        assert accepted is not None
        token, contributor = accepted
        assert contributor.kind == "human"
        assert await identities.authenticate_session(token) == contributor
        assert await identities.authorize(contributor, "project-a", "contribute")
        assert not await identities.authorize(contributor, "project-a", "governance")
        assert not await identities.authorize(contributor, "project-b", "read")
        assert await identities.accept_human_invitation(
            invitation, "another sufficiently long passphrase"
        ) is None


@pytest.mark.asyncio
async def test_local_owner_needs_no_enrollment_and_can_be_claimed_later():
    async with DatabaseManager(":memory:", seed_path=False) as db:
        identities = LocalIdentityStore(db)
        local = await identities.provision_local_owner()
        assert local is not None and local.instance_owner
        assert not await identities.owner_enrollment_required()
        assert await identities.provision_local_owner() is None
        await identities.attach_new_project_owner("project-a", local)

        claimed = await identities.enroll_first_owner(
            "owner", "Test Owner", "a sufficiently long passphrase"
        )
        assert claimed.principal_id == local.principal_id
        session = await identities.login("owner", "a sufficiently long passphrase")
        assert session is not None
        assert await identities.authorize(session[1], "project-a", "governance")
        with pytest.raises(ValueError, match="already enrolled"):
            await identities.enroll_first_owner(
                "second", "Second", "another sufficiently long passphrase"
            )


@pytest.mark.parametrize(("profile", "trusted"), [("PERSONAL_LOCAL", True), ("HIGH_ASSURANCE", False)])
def test_first_start_needs_no_enrollment_only_on_a_personal_machine(
    tmp_path, monkeypatch, profile, trusted
):
    monkeypatch.setenv("DAGGER_DEPLOYMENT_PROFILE", profile)

    class Generator:
        def __init__(self, *args, **kwargs):
            pass

        async def refresh_catalog(self):
            return []

        def start(self):
            pass

        async def aclose(self):
            pass

    app = create_app(
        db_path=tmp_path / "auto.db",
        checkpoint_path=tmp_path / "ckpt.db",
        container_dir=tmp_path / "containers",
        generator_factory=Generator,
        project=tmp_path,
        auto_local_owner=True,
    )
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        client.headers["Authorization"] = f"Bearer {app.state.api_auth_token}"
        identity = client.get("/api/auth/identity").json()
        assert identity["authenticated"] is trusted
        assert identity["local_trust_mode"] is trusted
        assert identity["owner_enrollment_required"] is not trusted
    assert (tmp_path / "local-trust.json").exists() is trusted
