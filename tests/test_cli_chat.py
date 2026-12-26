"""`dagger chat`: the terminal walkthrough, driven with scripted replies."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from dagger import chat as chat_module
from dagger import cli
from dagger.chat import Api, ApiError, Chat, Quit, clean, running_server, server_record
from dagger.db import DatabaseManager
from dagger.identity import LocalIdentityStore
from dagger.server import create_app

PASSPHRASE = "test-owner-passphrase"


class _OfflineGenerator:
    def __init__(self, *args, **kwargs):
        pass

    async def refresh_catalog(self):
        return []

    def start(self):
        pass

    async def aclose(self):
        pass


class Script:
    """Answer each prompt from the rule that matches the latest menu or prompt."""

    def __init__(self, reply):
        self.reply = reply
        self.output: list[str] = []
        self.prompts = 0

    def say(self, text: str) -> None:
        self.output.append(text)

    def ask(self, prompt: str) -> str:
        self.prompts += 1
        assert self.prompts < 200, "chat is looping:\n" + "\n".join(self.output[-30:])
        return self.reply(prompt, self.output)

    @property
    def text(self) -> str:
        return "\n".join(self.output)


def _option(output: list[str], label: str) -> str | None:
    """The number of a menu entry in the most recent menu."""
    for line in reversed(output):
        stripped = line.strip()
        if stripped == "q. Quit":
            continue
        number, _, text = stripped.partition(". ")
        if not number.isdigit():
            return None
        if text.startswith(label):
            return number
    return None


def _walkthrough(prompt: str, output: list[str]) -> str:
    if prompt == "Username":
        return "test-owner"
    if prompt.startswith("Project name"):
        return ""
    if prompt.startswith("In a sentence"):
        return "A household inventory app"
    if prompt == "Answer":
        return "Track what is in the house, offline, for one family"
    if prompt.startswith("Type '"):
        return prompt.split("'")[1]
    for label in (
        "Built-in template",
        "Create a project",
        "Generate the plan",
        "Approve it",
        "Publish its work items",
        "Review authorization",
    ):
        if number := _option(output, label):
            return number
    return "q"


def _enroll(db_path: Path) -> None:
    async def enroll() -> None:
        async with DatabaseManager(db_path) as db:
            await LocalIdentityStore(db).enroll_first_owner("test-owner", "Test Owner", PASSPHRASE)

    asyncio.run(enroll())


def _app(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    db_path = tmp_path / "chat.db"
    _enroll(db_path)
    app = create_app(
        db_path=db_path,
        checkpoint_path=tmp_path / "ckpt.db",
        container_dir=tmp_path / "containers",
        generator_factory=_OfflineGenerator,
        project=repo,
    )
    return app, repo.resolve()


def _chat(client: TestClient, repo: Path, script: Script, passphrase: str = PASSPHRASE) -> Chat:
    return Chat(
        Api(client),
        repo,
        ask=script.ask,
        ask_secret=lambda _: passphrase,
        say=script.say,
        sleep=lambda _: None,
    )


def test_setup_to_authorized_board_and_resume(tmp_path: Path) -> None:
    app, repo = _app(tmp_path)
    with TestClient(app) as client:
        script = Script(_walkthrough)
        _chat(client, repo, script).run()

        assert "Plan v1 is ready for review." in script.text
        assert "Plan approved." in script.text
        assert "Development authorized." in script.text
        assert "Board:" in script.text
        project = client.get("/api/projects").json()[0]
        assert project["workspace_path"] == str(repo)
        assert project["development_authorized"] is True

        # A second session opens the same project and goes straight to the board.
        again = Script(lambda prompt, output: "q")
        _chat(client, repo, again).run()
        assert "Board:" in again.text
        assert len(client.get("/api/projects").json()) == 1


def test_quitting_keeps_answers_and_approval_needs_the_typed_word(tmp_path: Path) -> None:
    app, repo = _app(tmp_path)
    with TestClient(app) as client:
        answered = []

        def quit_after_one(prompt: str, output: list[str]) -> str:
            if prompt == "Answer":
                if answered:
                    return ":q"
                answered.append(True)
            return _walkthrough(prompt, output)

        _chat(client, repo, Script(quit_after_one)).run()
        pid = client.get("/api/projects").json()[0]["project_id"]
        questions = client.get(f"/api/projects/{pid}/discovery").json()["questions"]
        assert sum(1 for q in questions if q["disposition"]) == 1

        refused = []

        def press_enter_at_approval(prompt: str, output: list[str]) -> str:
            if prompt.startswith("Type 'approve'"):
                if refused:
                    return ":q"
                refused.append(True)
                return ""
            return _walkthrough(prompt, output)

        script = Script(press_enter_at_approval)
        _chat(client, repo, script).run()
        assert "Nothing changed." in script.text
        assert client.get(f"/api/projects/{pid}/plans").json()[0]["status"] == "draft"


def test_wrong_passphrase_ends_without_access(tmp_path: Path) -> None:
    app, repo = _app(tmp_path)
    with TestClient(app) as client:
        script = Script(_walkthrough)
        with pytest.raises(chat_module.ChatError, match="Sign-in failed"):
            _chat(client, repo, script, passphrase="wrong-passphrase-entirely").run()
        assert "Invalid username or passphrase" in script.text


class _FakeApi:
    def __init__(self, detail):
        self.detail = detail
        self.posts: list[str] = []

    def get(self, path, **params):
        if path.endswith("/semantic-reviews"):
            return {"reviews": [dict(self.detail["review"], created_at="1")]}
        if "/semantic-reviews/" in path:
            return self.detail
        return []

    def post(self, path, body=None, **kwargs):
        self.posts.append(path)
        return {}


@pytest.mark.parametrize(("outcome", "eligible"), [("CORRECTIONS_REQUIRED", False), ("PASSED", True)])
def test_ai_plan_is_approvable_only_after_a_passing_review(outcome: str, eligible: bool) -> None:
    api = _FakeApi(
        {
            "review": {"review_id": "r1", "status": "COMPLETED", "outcome": outcome},
            "findings": [],
            "approval_eligible": eligible,
            "approval_eligibility": {"blocking_reasons": [] if eligible else ["Findings are open"]},
        }
    )
    menus: list[str] = []

    def ask(prompt: str) -> str:
        return "q"

    chat = Chat(api, Path("/repo"), ask=ask, ask_secret=ask, say=menus.append)
    with pytest.raises(Quit):
        chat.reviewed_draft({"plan_version_id": "p1", "version_number": 1, "snapshot": {}})
    offered = "\n".join(menus)
    assert ("Approve the plan" in offered) is eligible
    assert ("correct the findings" in offered) is not eligible
    assert api.posts == []


def test_refused_call_is_shown_not_raised() -> None:
    shown: list[str] = []
    chat = Chat(_FakeApi({}), Path("/repo"), ask=lambda _: "", ask_secret=lambda _: "", say=shown.append)
    chat.recover(ApiError(409, "Only a draft plan can be approved"))
    assert any("Only a draft plan can be approved" in line for line in shown)


def test_model_text_cannot_send_terminal_escapes() -> None:
    assert clean("a\x1b[2Jb\x07c\r\n") == "abc\n"


def test_server_record_needs_a_live_listening_process(tmp_path: Path, monkeypatch) -> None:
    listening = {("127.0.0.1", 8431)}
    # The suite blocks real loopback connections.
    monkeypatch.setattr(chat_module, "_listening", lambda host, port: (host, port) in listening)
    with server_record(tmp_path, 8431):
        assert running_server(tmp_path) == ("127.0.0.1", 8431)
        # A killed server leaves its record; its PID may since belong to someone else.
        listening.clear()
        assert running_server(tmp_path) is None
    listening.add(("127.0.0.1", 8431))
    assert running_server(tmp_path) is None
    (tmp_path / "server.json").write_text(f'{{"pid": {2**22 + 1}, "port": 8431}}', encoding="utf-8")
    assert running_server(tmp_path) is None
    (tmp_path / "server.json").write_text("not json", encoding="utf-8")
    assert running_server(tmp_path) is None


class _BoardApi:
    """A published board whose started task finishes on the next look."""

    def __init__(self, tasks):
        self.tasks = tasks
        self.calls: list[tuple[str, str, object]] = []
        self.looks = 0

    def get(self, path, **params):
        if path == "/api/tasks":
            if any(t["status"] == "Running" for t in self.tasks):
                self.looks += 1
                if self.looks > 1:
                    for task in self.tasks:
                        if task["status"] == "Running":
                            task["status"] = "Review"
            return [dict(t) for t in self.tasks]
        return {"logs": [{"log_id": "l1", "text": "wrote the file"}]}

    def call(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs.get("json")))
        self.tasks[0]["status"] = "Running"
        return {}

    def post(self, path, body=None, **kwargs):
        self.calls.append(("POST", path, body))
        return {}


def _task(ref: str, **extra) -> dict:
    return {
        "task_id": ref, "ref_code": ref, "title": f"Task {ref}", "status": "Backlog",
        "project_id": "p1", "run_id": f"run-{ref}", **extra,
    }


def _board_chat(api, replies: list[str], output: list[str]) -> Chat:
    remaining = iter(replies)
    chat = Chat(
        api, Path("/repo"), ask=lambda _: next(remaining), ask_secret=lambda _: "",
        say=output.append, sleep=lambda _: None,
    )
    chat.project_id = "p1"
    return chat


def test_start_offers_only_tasks_whose_dependencies_are_done() -> None:
    api = _BoardApi([_task("WI-001"), _task("WI-002", dependency_refs=["WI-001"])])
    output: list[str] = []
    # Menu: start a task, pick the only one offered, confirm.
    _board_chat(api, ["1", "1", "y"], output).execution()

    assert "Start a task (1 available)" in "\n".join(output)
    assert api.calls == [("PATCH", "/api/tasks/WI-001", {"status": "Running"})]
    assert any("wrote the file" in line for line in output)
    assert "WI-001: Review" in output


@pytest.mark.parametrize(("choice", "word", "expected"), [
    ("2", "approve", [("POST", "/api/tasks/WI-001/approve", None)]),
    ("3", "reject", [("POST", "/api/runs/run-WI-001/review", {"decision": False})]),
    ("2", "", []),
])
def test_finished_work_is_decided_only_with_the_typed_word(choice, word, expected) -> None:
    api = _BoardApi([_task("WI-001", status="Review")])
    _board_chat(api, ["1", choice, word], []).execution()
    assert api.calls == expected


def test_task_questions_are_answered_through_clarify() -> None:
    api = _BoardApi([_task(
        "WI-001", readiness="needs_clarification",
        backlog_review={"questions": ["Which database?", "Which port?"]},
    )])
    _board_chat(api, ["1", "SQLite", ""], []).execution()
    assert api.calls == [(
        "POST", "/api/tasks/WI-001/clarify",
        {"question_answers": [{"question": "Which database?", "answer": "SQLite"}]},
    )]


def test_chat_refuses_without_a_terminal(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DAGGER_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DAGGER_PROJECT", str(tmp_path))
    result = CliRunner().invoke(cli.app, ["-C", str(tmp_path), "chat"])
    assert result.exit_code == 2
    assert "interactive terminal" in result.output
