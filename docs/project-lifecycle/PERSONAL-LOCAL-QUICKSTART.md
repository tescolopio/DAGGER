# PERSONAL_LOCAL Quickstart

This guide adds DAGGER to an existing Git repository without copying DAGGER
into it or changing its Git history.

## Prerequisites

- Python 3.11 or newer and `uv`
- Node.js and npm
- Git
- At least one independently installed provider CLI or a local inference
  service, if you want AI-driven project discovery

Provider CLI authentication remains with the provider. Do not copy provider
tokens into DAGGER configuration. Metered API providers are excluded from
project discovery and planning by default.

## Install DAGGER once

From a DAGGER source checkout:

```sh
cd /path/to/dagger
cd frontend && npm install && npm run build && cd ..
uv tool install --editable .
```

The install is editable and refers to this checkout. Rebuild the frontend after
frontend changes. The built-in server binds to `127.0.0.1` by default.

## Open an existing repository

Keep the repository's existing uncommitted changes. Select the repository root
explicitly, especially when your current directory contains multiple Git
repositories:

```sh
cd /path/to/existing-repository
git status --short
dagger --project "$PWD"
```

DAGGER opens its local UI. Its board, project lifecycle, checkpoints, and run
history are stored under `~/.dagger/projects/`; they are not added to the
target repository by initialization. You can use the installed DAGGER from
any directory:

```sh
dagger --project /path/to/existing-repository
dagger --project /path/to/existing-repository info
dagger --project /path/to/existing-repository doctor
```

To keep the server in the foreground without opening a browser:

```sh
dagger --project /path/to/existing-repository --no-browser
```

`--project` (also `-C`) selects exactly one workspace; DAGGER does not
initialize every repository under a base directory. If a parent contains
multiple repositories, select the intended repository path rather than the
parent.

## Create or import a project

1. In the UI, select **+ New Project**.
2. Choose **Import Existing Project** to inspect a repository, or **Guided
   Project Discovery** for a new project.
3. For an import, enter the exact repository directory. DAGGER rejects
   ambiguous parent directories and does not overwrite existing files.
4. Choose **AI-driven** only when you want provider-backed discovery and
   planning. The project setup card is created with the project.
5. In **Project Overview → Trusted provider execution**, choose **Discover
   providers**. Review authentication and model availability; subscription
   allowance and reset windows may be unavailable.
6. Select only providers you explicitly trust to run locally, confirm the
   local-execution trust checkbox, and save. This setting is not an
   OS-enforced sandbox.
7. Start discovery from the project's **Discovery** view. Review generated
   requirements, architecture, backlog, and sprint proposals before approval.

If no provider is trusted, AI-driven discovery fails rather than substituting
a deterministic template. **Assisted template** is an explicit, visibly
labeled non-AI mode.

## Discover and inspect providers

Use the **Registry → Providers & subscriptions** dashboard to inspect
installation, authentication, executable location, CLI version, available
models, and reported subscription information. DAGGER displays unavailable
allowance data as unavailable; it does not infer a quota or reset window.

To refresh one provider from the CLI:

```sh
dagger --project "$PWD" discover agy
```

Replace `agy` with a supported provider ID such as `claude`, `codex`,
or `copilot`. Discovery probes the provider CLI and catalog; it does
not send a model-generation prompt. For login, use the provider's supported
interactive authentication flow or the provider's **Sign In / Re-Auth**
action. `dagger refresh` refreshes DAGGER's agent catalog; it is not the
per-provider discovery command.

## Reopen work and diagnostics

Run the same `dagger --project /path/to/repository` command after restarting
DAGGER; persistent local state is reloaded. Use the UI's project selector,
Task board, project Activity, and Execution views to inspect work and
provenance. `dagger info` reports the selected project and state directories;
`dagger doctor` reports local health and architectural invariants.

The CLI has no `init`, `status`, whole-run `pause`, or whole-run `resume`
subcommand. Sprint pause/resume actions are in the Sprints UI. The
`dagger run "<goal>" --task-id <id>` option executes an existing authorized
task; it is not a checkpoint-resume command.

## Owner enrollment

The first Project Owner must enroll explicitly in an interactive terminal for
the selected project:

```sh
cd /path/to/existing-repository
dagger identity enroll-owner
```

Use a unique passphrase. Do not enroll an actual owner automatically during
testing. DAGGER's local identity is not enterprise SSO or proof of a person's
identity outside this local application.

### Optional trusted local access

For a trusted single-user machine, you can opt out of DAGGER's sign-in for
this workspace after enrolling an owner:

```sh
dagger --project /path/to/existing-repository identity local-trust enable
dagger --project /path/to/existing-repository identity local-trust status
```

The setting persists across restarts. Local clients can act as the enrolled
owner without a password, including approving plans and authorizing execution.
Local agents running as your user can also impersonate that owner, so this mode
does not prevent an agent from authorizing its own work. Use it only if you
accept that limitation and trust local users and processes. Activity is
attributed to the owner, not proof that a human initiated it. It applies only to
`PERSONAL_LOCAL`; project membership and explicit approval actions still apply.
The UI displays a warning while it is active.

Restore sign-in with:

```sh
dagger --project /path/to/existing-repository identity local-trust disable
```

### Background API session recovery

The dashboard renews its background API session after a backend restart or
session rejection. Concurrent requests share renewal; browser tabs coordinate
through an origin-scoped lock when supported. Read-only requests are retried
once after renewal. State-changing requests, including approval and development
authorization, are never replayed automatically: inspect their outcome before
submitting them again. Genuine identity or permission failures remain errors.
Trusted-local mode does not require interactive sign-in during recovery.

Session and identity cookies are scoped by localhost port because browser
cookies otherwise ignore ports. After upgrading from older, unscoped cookies,
users with normal identity authentication may need to sign in once again.
Keep each instance on a distinct port and refresh tabs after upgrading the UI.
Successful dashboard polling clears stale polling errors without clearing
unrelated action errors.

## Development checks

From the DAGGER checkout:

```sh
uv run pytest -v
cd frontend && npm run build
```
