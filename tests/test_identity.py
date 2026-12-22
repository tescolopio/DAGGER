import pytest

from dagger.db import DatabaseManager
from dagger.identity import LocalIdentityStore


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
