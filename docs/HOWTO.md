# DAGGER HOWTO

Every `dagger` command, grouped by what you want to do. For installation, see
the [README](../README.md#install). Run `dagger --help`, or add `--help` to any
command, to see the same options from your installed copy.

## Command index

| Command | What it does |
| --- | --- |
| [`dagger`](#start-dagger) | Start DAGGER for the current repository and open the UI |
| [`dagger setup`](#set-up-a-project) | Guided first run |
| [`dagger chat`](#work-in-the-terminal) | Questions, plan, approval and tasks without the UI |
| [`dagger serve`](#start-dagger) | Start the server without opening a browser |
| [`dagger standalone`](#work-with-several-repositories) | Serve several saved repositories from one server |
| [`dagger workspace list`](#work-with-several-repositories) | List saved repositories |
| [`dagger workspace add`](#work-with-several-repositories) | Save a repository |
| [`dagger workspace switch`](#work-with-several-repositories) | Choose the active repository |
| [`dagger run`](#run-a-goal) | Start a goal without the UI |
| [`dagger info`](#check-and-diagnose) | Show the project and where its state lives |
| [`dagger doctor`](#check-and-diagnose) | Run health checks |
| [`dagger discover`](#providers-models-and-agents) | Probe one provider and save its models |
| [`dagger roles`](#providers-models-and-agents) | Show or set the model for each role |
| [`dagger refresh`](#providers-models-and-agents) | Refresh the agent and capability catalog |
| [`dagger identity enroll-owner`](#sign-in-and-local-trust) | Optional: add a username and passphrase |
| [`dagger identity local-trust`](#sign-in-and-local-trust) | Turn no-login access on or off |
| [`dagger update`](#update-or-remove-dagger) | Update DAGGER |

## Choose the project

Most commands act on one project: the git root of the current directory. To
name another one, put `-C <path>` (or `--project <path>`) **before** the
command:

```sh
dagger -C ~/code/my-project info
dagger -C ~/code/my-project doctor
```

`dagger update` and `dagger workspace ...` don't act on a single project.

## Set up a project

```sh
dagger setup            # check tools and build the UI
dagger setup --check    # report only; change nothing
```

`dagger setup` asks before it changes anything. It exits with an error if
`git`, `uv`, `node` or `npm` is missing.

## Start DAGGER

```sh
dagger                     # start and open the UI
dagger --no-browser        # start without opening a browser
dagger --port 9000         # use a specific port
dagger serve               # server only
dagger serve --port 9000   # server only, on a specific port
```

The server listens on `127.0.0.1` port 8420. Plain `dagger` takes the next free
port if 8420 is busy; `dagger serve` does not. Both accept `--host`, but leave
it on loopback unless you have added your own access controls. Options for
`serve` go after `serve`. Press Ctrl+C to stop the server.

## Work in the terminal

```sh
cd ~/code/my-project
dagger chat
```

`dagger chat` takes a project from setup to running tasks without the UI, and
works over SSH and in WSL. It asks you to trust providers, asks the discovery
questions, shows the plan and its independent review, then publishes,
authorizes, starts tasks and shows finished work for your approval.

- **Answering:** type an answer or option numbers. Enter accepts a
  recommendation. `:skip` defers, `:unknown` says you don't know, `:delegate`
  lets the AI propose.
- **Leaving:** `:q` or Ctrl+C. Progress is saved; run `dagger chat` again.
- **Approving:** approve, authorize, reject and provider trust need the word
  typed out, so the command needs an interactive terminal.
- **Server:** it joins a running `dagger` or `dagger serve` for the project.
  Otherwise it runs its own until you leave, which interrupts running tasks
  (they are recovered on the next start). For long runs over SSH, use `tmux`,
  or start `dagger serve` first.

The UI and the chat share the same project, so you can switch between them.
Manual-mode projects, backlog editing, sprints and change requests are only in
the UI. To open the UI from another computer, forward the port:
`ssh -L 8420:127.0.0.1:8420 <host>`, then browse to `http://127.0.0.1:8420`.

## Work with several repositories

Running `dagger` in each repository is enough for most work. To serve several
from one server instead:

```sh
dagger workspace add ~/code/project-a    # save a repository; prints its ID
dagger workspace add ~/code/project-b
dagger workspace list                    # * marks the active one
dagger workspace switch <ID>             # change the active one
dagger standalone                        # serve the saved repositories
dagger -C ~/code/project-a standalone    # save it, make it active, then serve
dagger standalone --port 9000
```

`dagger standalone` doesn't open a browser; go to `http://127.0.0.1:8420`.

## Run a goal

```sh
dagger run "Add input validation to the upload form"
dagger run "Add input validation" --task-id <ID>    # run an existing task
```

Project approval gates still apply to existing tasks. `--task-id` runs a task;
it doesn't resume an earlier run from a checkpoint.

## Check and diagnose

```sh
dagger info              # project, state, containers, install path, UI status
dagger doctor            # health and invariant checks
dagger doctor --live     # also send read-only test requests to active providers
dagger doctor --json     # full report as JSON
```

`--live` calls your providers, so it can use subscription allowance.

## Providers, models and agents

```sh
dagger discover claude                # also: codex, agy, copilot, local, groq, api, tavily
dagger roles                          # show role assignments as JSON
dagger roles planner claude <MODEL>   # set ROLE PROVIDER MODEL
dagger refresh                        # refresh the agent and capability catalog
```

The roles are `planner`, `worker`, `auditor`, `intake` and `backlog`. A model
must appear in the provider's discovery results before you can assign it, so
run `dagger discover <provider>` first.

To let DAGGER use a provider on a project, open **Project Overview → Trusted
provider execution** in the UI and select it.

## Sign-in and local trust

In the default `PERSONAL_LOCAL` profile there is nothing to set up: on first
start DAGGER creates a local owner with no passphrase and turns local trust on.
**Any process running as you, including the agents DAGGER launches, can then
act as the Project Owner, including approving plans and authorizing
development.** To require sign-in:

```sh
dagger identity enroll-owner           # interactive; choose a username and passphrase
dagger identity local-trust disable    # require sign-in from now on
dagger identity local-trust status
dagger identity local-trust enable     # back to no sign-in
```

`disable` is refused until a passphrase exists, so you can't lock yourself out.
`HIGH_ASSURANCE` deployments create no automatic owner; run `enroll-owner`
first.

## Update or remove DAGGER

```sh
dagger update                             # pull, then refresh what changed
dagger --update                           # same thing
dagger update --skip-pull --reinstall     # reinstall and rebuild this checkout
dagger update --no-frontend               # don't rebuild the UI
uv tool uninstall dagger-control-plane    # remove the command
```

For an editable git checkout, `dagger update` needs a clean working tree on a
branch. It runs `git pull --ff-only`, reinstalls when `pyproject.toml` or
`uv.lock` changed, and rebuilds the UI when frontend files changed or the build
is missing. Other `uv` tool installs are upgraded with `uv tool upgrade`.
Restart any running server afterwards.

## Shell completion

```sh
dagger --install-completion    # install for the current shell
dagger --show-completion       # print the script instead
```

## Settings

| Variable | Default | Effect |
| --- | --- | --- |
| `DAGGER_HOME` | `~/.dagger` | Where DAGGER keeps projects and agents |
| `DAGGER_DATA_DIR` | per project | State directory for one project |
| `DAGGER_CONTAINERS_DIR` | `~/.dagger/containers` | Your agent definitions |
| `DAGGER_CLI_TIMEOUT_SECONDS` | 120 | Limit for one worker CLI call |
| `DAGGER_PROJECT_AI_TIMEOUT_SECONDS` | 600 | Limit for one discovery or planning call |
| `DAGGER_<PROVIDER>_EXECUTABLE` | found on `PATH` | Absolute path to a provider CLI |
| `DAGGER_CODESCALPEL` | on | Set to `0` to stop giving workers Code Scalpel |

Semantic review keeps a fixed 120-second limit. A new tiered `agy` model ID,
such as one ending in `-high`, is passed to `agy` as written.

## Helper script

```sh
./scripts/setup_codescalpel_clis.sh    # register Code Scalpel with agy, once
```

Run it from the DAGGER checkout. Other provider CLIs get Code Scalpel
automatically.
