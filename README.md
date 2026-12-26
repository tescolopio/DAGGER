# DAGGER

DAGGER (Dynamic Agent Graph & Gateway for Execution Routing) is a local-first
control plane for coordinating specialist agents, a SQLite Kanban board, an
atomic filesystem blackboard, and a live execution graph.

## Install

You need Git, Python 3.11 or newer, [uv](https://docs.astral.sh/uv/) and
Node.js 18, 20 or 22+ on Linux, WSL or macOS.

```sh
git clone https://github.com/tescolopio/DAGGER.git
cd DAGGER
cd frontend && npm install && npm run build && cd ..
uv tool install --editable .
```

The install is editable, so `dagger` always runs this checkout.
`external/SkillForge` is a private submodule used to maintain the bundled
skills. The skills are already committed, so skip `--recurse-submodules`.

## Start

Sign in to at least one provider CLI (see [Providers](#providers)), then run
these in the project you want agents to work on:

```sh
cd ~/code/my-project
dagger setup            # first time: check tools and build the UI
dagger                  # start DAGGER and open the UI
dagger chat             # or work entirely in the terminal
```

In **Project Overview → Trusted provider execution**, discover providers, select
the ones you trust to run locally and save.

There is no account to create and no sign-in: on first start DAGGER makes a
local owner and trusts this machine. Any process running as you, including the
agents, can then approve plans and authorize development. See
[Sign-in](docs/HOWTO.md#sign-in-and-local-trust) to require a passphrase.

## Everyday commands

| Command | What it does |
| --- | --- |
| `dagger` | Start DAGGER for this repository and open the UI |
| `dagger chat` | Answer questions, approve plans and run tasks in the terminal |
| `dagger --no-browser` | Start without opening a browser |
| `dagger setup --check` | Report what is ready, without changing anything |
| `dagger info` | Show the project and where its state lives |
| `dagger doctor` | Run health checks |
| `dagger update` | Update DAGGER; restart the server afterwards |
| `dagger --help` | List all commands |

**[HOWTO](docs/HOWTO.md)** covers every command, option and setting.

## How it works with your project

- **Project:** the git root of the current directory (or `-C <path>`).
- **State:** the board, run history, checkpoints and file bus live in
  `~/.dagger/projects/<repo>-<hash>/`, so the project tree stays clean.
  Running inside this DAGGER checkout keeps using its own `data/`.
- **Agents:** the catalog in `containers/` plus your own definitions in
  `~/.dagger/containers/` (which wins on a clash, is hot-reloaded and is
  where the generator exports). It is shared by all projects.
- **Skills:** DAGGER's SkillForge and `dagger-*` skills are always available;
  a project's own skills (`.agent/`, `.agents/`, `.claude/` `skills/`) are
  added and win on a name clash.
- **Server:** loopback only, on port 8420, or the next free port when
  another project's DAGGER holds it. `--port`, `--host` and `--no-browser`
  are available; `dagger serve` starts the server without opening a browser.

## Providers

Install and authenticate any desired official `claude`, `codex`, `agy`, and
`copilot` CLIs locally using their subscription login flows. DAGGER launches
these binaries as subprocesses and removes their corresponding metered API key
environment variables from the child environment. An OpenAI-compatible local
server can instead be used at `http://127.0.0.1:8080/v1`; explicitly configured
metered API containers require separate paid-consumption authorization and are
not eligible for project discovery or planning by default.

Optionally set `TAVILY_API_KEY` in the environment to enrich capability
discovery with recent external information; without it discovery uses local
probes and baseline heuristics. Run `dagger refresh` to refresh the
catalog immediately, or use the refresh button in the registry.

Create a goal on the board or run `dagger run "your goal"`. Milestones
are audited against their definitions of done and require human approval before
completion. Execution events can be inspected on the live graph.

### Code Scalpel MCP for workers

Every worker gets the [Code Scalpel](https://github.com/3D-Tech-Solutions/code-scalpel)
MCP server (pinned `codescalpel@2.1.4`) so it can read, trace and refactor code by
symbol in the *target* project, which needs no MCP config of its own. Read-only
containers (no `write`/`edit`/`shell` tools) get only the analysis tools; the two
file-writing tools, `update_symbol` and `rename_symbol`, are blocked by each CLI's
own permission flags, not just by prompt text. Set `DAGGER_CODESCALPEL=0` to turn
it off.

| CLI | How Code Scalpel is supplied | Read-only enforcement |
| --- | --- | --- |
| `claude` | `--mcp-config` + `--strict-mcp-config` per run | `--disallowedTools` |
| `copilot` | `--additional-mcp-config` per run | `--deny-tool` |
| `codex` | `-c mcp_servers.codescalpel.*` per run | `--sandbox read-only` |
| `agy` | user-level `agy mcp add` | deny rules in `--settings` |

agy can't receive an MCP server per run, so register Code Scalpel once with
`./scripts/setup_codescalpel_clis.sh`. Code Scalpel creates a `.code-scalpel/`
directory in the target project, so add it to that project's `.gitignore`.

The Gemini CLI is no longer supported; saved `gemini` containers load as `agy`.
Because agy silently truncates very long prompts, DAGGER sends it at most
150 KB and routes larger work to another provider.

## Security

DAGGER is intended for a trusted local machine. It provides project-scoped
local human and agent identities. In the default `PERSONAL_LOCAL` profile no
sign-in is required, so any local process can act as the Project Owner; in
`HIGH_ASSURANCE` the owner must enroll interactively. It does not provide external identity, MFA, or enterprise
administration. Subscription and local providers run with the local user's
permissions, and verification commands generated in a plan run automatically
before final human approval; neither is an OS sandbox. Explicitly trust each
provider for a project, review generated changes, and keep the server bound to
loopback unless you add and verify stronger access controls.

## Development

Install the UI packages first; one test compiles the API client with them.

```sh
cd frontend && npm install && npm run build && cd ..
uv run pytest -v
```

## License

[MIT](LICENSE)
