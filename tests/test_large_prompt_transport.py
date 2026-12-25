"""Regression coverage for transporting realistic project prompts without argv overflow."""
import asyncio
import hashlib
import json
import sys

import pytest

from dagger.providers.cli_runners import (
    AgyCliRunner,
    ClaudeCliRunner,
    CodexCliRunner,
    CopilotCliRunner,
    _prepare_prompt_transport,
)
from dagger.providers.base import ProviderError
from dagger.schema import AgentContainer, DefinitionOfDone, TaskEnvelope


@pytest.mark.parametrize("runner_cls", [ClaudeCliRunner, CodexCliRunner, CopilotCliRunner])
@pytest.mark.parametrize("size", [150_000, 250_000, 500_000])
@pytest.mark.asyncio
async def test_large_prompt_reaches_child_stdin(monkeypatch, tmp_path, runner_cls, size):
    """Use a harmless child process to check the full payload and EOF."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("dagger.providers.cli_runners.resolve_cli_executable", lambda provider: provider)
    payload = "é" * (size // 2)
    expected = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    agent = AgentContainer(
        name="synthetic", role="developer", provider=runner_cls.executable,
        model="synthetic", system_prompt="", allowed_tools=["read"],
    )
    task = TaskEnvelope(
        task_id="task", run_id="run", kanban_id="board", container_id="agent",
        prompt=payload, dod=DefinitionOfDone(acceptance_criteria=[]),
        worktree_path=str(tmp_path),
    )
    real_create = asyncio.create_subprocess_exec
    seen = {}

    async def create(*args, **kwargs):
        seen["args"] = args
        seen["stdin"] = kwargs["stdin"]
        assert max(len(arg.encode("utf-8")) for arg in args) < 24_576
        return await real_create(
            sys.executable,
            "-c",
            "import sys,hashlib; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())",
            **kwargs,
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    assert await runner_cls().run(agent, task) == expected
    assert seen["stdin"].closed
    if runner_cls is CopilotCliRunner:
        assert "-p" not in seen["args"]
    if runner_cls is CodexCliRunner:
        assert seen["args"][-1] == "-"


def test_agy_prompt_past_truncation_point_is_refused():
    prompt = "x" * 200_000
    with pytest.raises(ProviderError, match="would truncate"):
        _prepare_prompt_transport("agy", ["agy", "-p", prompt], prompt)


def test_large_agy_prompt_moves_to_stream_json_stdin():
    prompt = "x" * 140_000
    args, payload = _prepare_prompt_transport("agy", ["agy", "-p", prompt, "--model", "m"], prompt)
    assert args == [
        "agy", "-p=", "--input-format", "stream-json", "--output-format", "stream-json", "--model", "m",
    ]
    assert json.loads(payload) == {"event": "user", "message": {"content": prompt}}
    assert payload.endswith(b"\n")


def test_agy_parses_stream_result():
    runner = AgyCliRunner()
    stream = "\n".join([
        json.dumps({"event": "init"}),
        json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "done\n"}}),
    ])
    assert runner.parse(stream, None) == "done"
    with pytest.raises(ProviderError, match="boom"):
        runner.parse(json.dumps({"event": "result", "result": {"status": "ERROR", "error": "boom"}}), None)
    with pytest.raises(ProviderError, match="without a result"):
        runner.parse(json.dumps({"event": "init"}), None)


def test_small_prompt_keeps_original_invocation():
    args = ["copilot", "-p", "short prompt", "--silent"]
    assert _prepare_prompt_transport("copilot", args, "short prompt") == (args, None)

@pytest.mark.asyncio
async def test_launch_error_is_safe_and_closes_prompt_input(monkeypatch, tmp_path):
    import errno

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("dagger.providers.cli_runners.resolve_cli_executable", lambda provider: provider)
    agent = AgentContainer(
        name="synthetic", role="developer", provider="codex",
        model="synthetic", system_prompt="", allowed_tools=["read"],
    )
    task = TaskEnvelope(
        task_id="task", run_id="run", kanban_id="board", container_id="agent",
        prompt="x" * 250_000, dod=DefinitionOfDone(acceptance_criteria=[]),
        worktree_path=str(tmp_path),
    )
    seen = {}

    async def fail(*args, **kwargs):
        seen["stdin"] = kwargs["stdin"]
        raise OSError(errno.E2BIG, "synthetic private diagnostic")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail)
    from dagger.providers.base import ProviderInvocationError
    with pytest.raises(ProviderInvocationError, match="OS error 7") as exc:
        await CodexCliRunner().run(agent, task)
    assert "private diagnostic" not in str(exc.value)
    assert seen["stdin"].closed
    assert not list(tmp_path.glob(".dagger-codex-*.txt"))
