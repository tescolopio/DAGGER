"""Interactive terminal walkthrough of a project: discovery, planning, approval and runs.

`dagger chat` is only a client of the HTTP API the web UI uses, so permission checks,
approval gates and the audit trail are the same for both. Every step is derived from
server state, which is what makes quitting and resuming safe.
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import typer

from dagger import paths

_RECORD = "server.json"
_CONTROL_CHARS = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_REVIEW_WAITING = ("PENDING", "IN_PROGRESS")
_PASSING = ("PASSED", "PASSED_WITH_OBSERVATIONS")
_ACTIVE = ("Planning", "Running", "DoD Audit")


class Quit(Exception):
    """The user asked to leave."""


class ChatError(Exception):
    """A problem that ends the session with a message."""


class ApiError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def clean(text: Any) -> str:
    """Drop terminal escape sequences; model and tool output is untrusted."""
    return _CONTROL_CHARS.sub("", str(text))


# ---------------------------------------------------------------------------
# Finding or starting the server
# ---------------------------------------------------------------------------


@contextmanager
def server_record(state_dir: Path, port: int) -> Iterator[None]:
    """Note which port serves this project's state, so `dagger chat` can join it."""
    state_dir.mkdir(parents=True, exist_ok=True)
    record = state_dir / _RECORD
    temporary = state_dir / f"{_RECORD}.{os.getpid()}.tmp"
    temporary.write_text(json.dumps({"pid": os.getpid(), "port": port}), encoding="utf-8")
    os.replace(temporary, record)
    try:
        yield
    finally:
        if _read_record(state_dir).get("pid") == os.getpid():
            record.unlink(missing_ok=True)


def _read_record(state_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads((state_dir / _RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _listening(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def running_server(state_dir: Path) -> tuple[str, int] | None:
    """Host and port of a live DAGGER process for this state directory, if recorded."""
    record = _read_record(state_dir)
    pid, port = record.get("pid"), record.get("port")
    if not isinstance(pid, int) or not isinstance(port, int) or pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        return None  # Another user's process reused the PID.
    # A record can outlive its server (SIGTERM skips cleanup), so require a listener.
    for host in ("127.0.0.1", "::1"):
        if _listening(host, port):
            return host, port
    return None


@contextmanager
def _own_server(state_dir: Path, port: int) -> Iterator[None]:
    """Serve on loopback in a background thread for the length of the session."""
    import uvicorn

    state_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(state_dir / "chat-server.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    server = uvicorn.Server(
        uvicorn.Config("dagger.server:app", host="127.0.0.1", port=port, log_config=None)
    )
    thread = threading.Thread(target=server.run, name="dagger-chat-server", daemon=True)
    try:
        thread.start()
        while not server.started:
            if not thread.is_alive():
                raise ChatError(f"DAGGER did not start; see {state_dir / 'chat-server.log'}")
            time.sleep(0.05)
        with server_record(state_dir, port):
            yield
    finally:
        server.should_exit = True
        thread.join(timeout=30)
        root.removeHandler(handler)
        handler.close()


@contextmanager
def connect(project: Path, free_port: Callable[[], int]) -> Iterator[tuple[httpx.Client, bool]]:
    """Yield an API client and whether this process owns the server behind it."""
    state_dir = paths.project_state_dir(project)
    found = running_server(state_dir)
    owns = found is None
    host, port = found or ("127.0.0.1", free_port())
    with _own_server(state_dir, port) if owns else _existing():
        try:
            token = (state_dir / "session.token").read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ChatError(f"Cannot read the session token in {state_dir}: {exc}") from exc
        with httpx.Client(
            base_url=f"http://[::1]:{port}" if host == "::1" else f"http://{host}:{port}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(None, connect=5),
            trust_env=False,
        ) as client:
            try:
                response = client.get("/api/project")
            except httpx.HTTPError as exc:
                raise ChatError(f"Cannot reach DAGGER on port {port}: {exc}") from exc
            if response.status_code != 200 or response.json().get("state_dir") != str(state_dir):
                raise ChatError(
                    f"The server on port {port} did not accept this project's session token. "
                    "Stop it, start `dagger` again, then run `dagger chat`."
                )
            yield client, owns


@contextmanager
def _existing() -> Iterator[None]:
    yield


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------


class Api:
    def __init__(self, http: httpx.Client) -> None:
        self.http = http

    def call(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self.http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise ChatError(f"Lost the connection to DAGGER: {exc}") from exc
        if response.status_code >= 400:
            raise ApiError(response.status_code, _detail(response))
        return response.json()

    def get(self, path: str, **params: Any) -> Any:
        return self.call("GET", path, params=params or None)

    def post(self, path: str, body: Any = None, **kwargs: Any) -> Any:
        return self.call("POST", path, json={} if body is None else body, **kwargs)

    def login(self, username: str, password: str) -> None:
        origin = str(self.http.base_url).rstrip("/")
        self.post(
            "/api/auth/login",
            {"username": username, "password": password},
            headers={"Origin": origin},
        )


def _detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = response.text
    if isinstance(detail, dict):
        blockers = "".join(f"\n  - {item}" for item in detail.get("blockers") or [])
        return f"{detail.get('message', 'Request refused')}{blockers}"
    if isinstance(detail, list):
        return "; ".join(str(i.get("msg", i)) if isinstance(i, dict) else str(i) for i in detail)
    return str(detail or f"Request failed ({response.status_code})")


# ---------------------------------------------------------------------------
# Conversation
# ---------------------------------------------------------------------------


class Chat:
    def __init__(
        self,
        api: Api,
        project_root: Path,
        *,
        ask: Callable[[str], str],
        ask_secret: Callable[[str], str],
        say: Callable[[str], None],
        owns_server: bool = False,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.api = api
        self.root = project_root
        self._ask = ask
        self._ask_secret = ask_secret
        self._say = say
        self.owns_server = owns_server
        self.sleep = sleep
        self.project_id = ""

    # -- input and output ---------------------------------------------------

    def say(self, text: Any = "") -> None:
        self._say(clean(text))

    def ask(self, prompt: str) -> str:
        reply = self._ask(clean(prompt)).strip()
        if reply == ":q":
            raise Quit
        return reply

    def confirm(self, prompt: str) -> bool:
        return self.ask(f"{prompt} [y/N]").lower() in {"y", "yes"}

    def typed(self, word: str, consequence: str) -> bool:
        """Governance actions need the word typed out, not a reflex Enter."""
        self.say(consequence)
        if self.ask(f"Type '{word}' to continue, or press Enter to go back").lower() == word:
            return True
        self.say("Nothing changed.")
        return False

    def choose(self, title: str, options: list[tuple[str, str]]) -> str:
        """Numbered menu; Enter takes the first option. Quit is always offered."""
        self.say()
        self.say(title)
        for number, (_, label) in enumerate(options, 1):
            self.say(f"  {number}. {label}")
        self.say("  q. Quit")
        while True:
            reply = self.ask("Choose [1]") or "1"
            if reply.lower() == "q":
                raise Quit
            if reply.isdigit() and 1 <= int(reply) <= len(options):
                return options[int(reply) - 1][0]
            self.say("Enter one of the numbers above, or q.")

    # -- session ------------------------------------------------------------

    def run(self) -> None:
        self.say("DAGGER chat. Type :q at any prompt to leave; your progress is saved.")
        try:
            self.sign_in()
            self.open_project()
            while True:
                try:
                    self.step()
                except ApiError as exc:
                    self.recover(exc)
        except Quit:
            self.say("Goodbye. Run `dagger chat` to pick up where you left off.")

    def recover(self, exc: ApiError) -> None:
        self.say()
        self.say(f"DAGGER refused that: {exc.detail}")
        if exc.status == 401:
            self.sign_in()
            return
        if self.choose("What next?", [("retry", "Continue"), ("providers", "Change trusted providers")]) == "providers":
            self.trust_providers()

    def sign_in(self) -> None:
        identity = self.api.get("/api/auth/identity")
        if identity.get("owner_enrollment_required"):
            raise ChatError(
                "No Project Owner exists. Restart DAGGER; in HIGH_ASSURANCE run "
                "`dagger identity enroll-owner` first."
            )
        if identity.get("authenticated"):
            return
        for _ in range(3):
            username = self.ask("Username")
            try:
                self.api.login(username, self._ask_secret("Passphrase"))
                return
            except ApiError as exc:
                self.say(exc.detail)
        raise ChatError("Sign-in failed.")

    def open_project(self) -> None:
        projects = self.api.get("/api/projects")
        here = [p for p in projects if p.get("workspace_path") == str(self.root)]
        if here:
            project = here[0]
        else:
            options = [("new", f"Create a project for {self.root}")]
            options += [(p["project_id"], f"Open '{p['name']}'") for p in projects]
            picked = self.choose("No project is linked to this repository yet.", options)
            project = (
                self.create_project()
                if picked == "new"
                else next(p for p in projects if p["project_id"] == picked)
            )
        self.project_id = project["project_id"]
        self.say(f"Project: {project['name']}")
        if project.get("ai_mode") == "MANUAL":
            raise ChatError("This project is in Manual mode, which `dagger chat` does not cover. Use the web UI.")
        if project.get("ai_mode") == "AI_DRIVEN" and project.get("deployment_profile") == "PERSONAL_LOCAL":
            policy = self.api.get("/api/dynamic/policies", project_id=self.project_id).get("project_policy") or {}
            if not (policy.get("allowed_providers") and policy.get("execution_trust_confirmed")):
                self.trust_providers()

    def create_project(self) -> dict[str, Any]:
        name = self.ask(f"Project name [{self.root.name}]") or self.root.name
        description = self.ask("In a sentence or two, what do you want to build or change?")
        mode = self.choose(
            "How should DAGGER ask questions and plan?",
            [
                ("AI_DRIVEN", "AI-driven, using your provider subscriptions"),
                ("ASSISTED_TEMPLATE", "Built-in template questions, no AI calls"),
            ],
        )
        return self.api.post(
            "/api/projects",
            {
                "name": name,
                "description": description,
                "workspace_path": str(self.root),
                "setup_mode": "guided_discovery",
                "ai_mode": mode,
            },
        )["project"]

    def trust_providers(self) -> None:
        self.say("Looking for provider CLIs...")
        found = self.api.post("/api/dynamic/providers/discover").get("providers", [])
        # The same eligibility rule as the web UI.
        eligible = [
            p
            for p in found
            if p.get("enabled")
            and p.get("healthy")
            and p.get("category") in ("subscription_cli", "local_inference")
            and p.get("cost_tier") in ("flat_subscription", "local_free")
            and p.get("auth_status") in ("authenticated", "not_required")
            and any(m.get("is_llm") for m in p.get("models", []))
        ]
        if not eligible:
            self.say("No signed-in provider was found. Sign in to a provider CLI in another terminal.")
            self.choose("Then:", [("again", "Look again")])
            return self.trust_providers()
        self.say("Providers that can run on this machine:")
        for number, provider in enumerate(eligible, 1):
            self.say(f"  {number}. {provider.get('name') or provider['provider_id']}")
        self.say("Trusting two or more lets one review another's plan.")
        while True:
            reply = self.ask("Numbers to trust, separated by commas [all]")
            picked = _numbers(reply, len(eligible)) if reply else list(range(len(eligible)))
            if picked:
                break
            self.say("Enter numbers from the list.")
        chosen = [eligible[i]["provider_id"] for i in picked]
        if not self.typed(
            "trust",
            f"DAGGER may run {', '.join(chosen)} for this project with your user's permissions. "
            "This is not operating-system isolation.",
        ):
            raise Quit
        self.api.call(
            "PUT",
            f"/api/dynamic/policies/project/{self.project_id}",
            json={"allowed_providers": chosen, "execution_trust_confirmed": True},
        )

    # -- next step ----------------------------------------------------------

    def path(self, suffix: str = "") -> str:
        return f"/api/projects/{self.project_id}{suffix}"

    def step(self) -> None:
        for decision in self.api.get("/api/decisions", project_id=self.project_id, status="pending"):
            if decision.get("blocking"):
                return self.resolve(decision)
        plans = [p for p in self.api.get(self.path("/plans")) if p["status"] != "superseded"]
        plan = max(plans, key=lambda p: p["version_number"], default=None)
        if plan is None:
            return self.discovery()
        if plan["status"] == "draft":
            return self.draft(plan)
        if plan["status"] == "approved":
            return self.publish(plan)
        if not (plan.get("development_authorized") and self.api.get(self.path())["development_authorized"]):
            return self.authorize(plan)
        return self.execution()

    def resolve(self, decision: dict[str, Any]) -> None:
        self.say()
        self.say(f"Decision needed: {decision['title']}")
        self.say(decision.get("description", ""))
        options = [
            (o["option_id"], f"{o.get('label') or o.get('title') or o['option_id']}")
            for o in decision.get("options", [])
        ]
        picked = self.choose("Your decision:", [*options, ("", "Answer in your own words")])
        notes = "" if picked else self.ask("Answer")
        if not picked and not notes:
            return
        self.api.post(
            f"/api/decisions/{decision['decision_id']}/resolve",
            {"action": "answer", "selected_option_id": picked or None, "resolution_notes": notes},
        )

    # -- discovery ----------------------------------------------------------

    def discovery(self) -> None:
        state = self.api.get(self.path("/discovery"))
        questions = state["questions"]
        unanswered = [q for q in questions if not q.get("disposition")]
        if unanswered:
            self.say()
            self.say(
                f"{len(unanswered)} question(s). Enter accepts a recommendation; "
                ":skip defers, :unknown if you don't know, :delegate lets the AI propose."
            )
            for number, question in enumerate(unanswered, 1):
                self.answer(question, f"{number}/{len(unanswered)}")
            return
        if not questions and not state["turns"]:
            return self.more_questions("")

        readiness = state["readiness"]
        still_open = [q for q in questions if q.get("disposition") not in ("answered", "recommended_accepted")]
        self.say()
        self.say(f"Readiness: {readiness['score']}/100")
        options: list[tuple[str, str]] = []
        if readiness["ready_for_planning"]:
            options.append(("plan", "Generate the plan"))
        else:
            for blocker in readiness["blockers"]:
                self.say(f"  blocked: {blocker}")
        if still_open:
            options.append(("revisit", f"Answer {len(still_open)} skipped or open question(s)"))
        options += [("more", "Ask me more questions"), ("note", "Add information, then ask more")]
        options.append(("assume", "Approve the assumptions DAGGER has made"))
        picked = self.choose("What next?", options)
        if picked == "plan":
            self.generate_plan()
        elif picked == "revisit":
            for number, question in enumerate(still_open, 1):
                self.answer(question, f"{number}/{len(still_open)}", revisit=True)
        elif picked in ("more", "note"):
            self.more_questions(self.ask("Information to add") if picked == "note" else "")
        else:
            self.approve_assumptions()

    def answer(self, question: dict[str, Any], position: str, *, revisit: bool = False) -> None:
        options = question.get("options") or []
        recommended = question.get("recommended_answer")
        self.say()
        self.say(f"[{position}] ({question.get('importance')}) {question['prompt']}")
        if question.get("why_it_matters"):
            self.say(f"  Why it matters: {question['why_it_matters']}")
        for number, option in enumerate(options, 1):
            self.say(f"  {number}. {option}")
        if recommended:
            self.say(f"  Recommended: {recommended}")
        reply = self.ask("Answer")
        body: dict[str, Any]
        if reply == ":skip":
            body = {"disposition": "deferred"}
        elif reply == ":unknown":
            body = {"disposition": "unknown"}
        elif reply == ":delegate":
            body = {"disposition": "delegated", "delegated_to": "ai"}
        elif not reply and recommended:
            body = {"disposition": "recommended_accepted", "answer_value": recommended}
        elif not reply:
            self.say("  Skipped for now.")
            body = {"disposition": "deferred"}
        else:
            picked = _numbers(reply, len(options))
            single = question.get("question_type") != "multi_select"
            if picked and not (single and len(picked) > 1):
                reply = ", ".join(options[i] for i in picked)
            body = {"disposition": "answered", "answer_value": reply}
        # Saved one at a time, so quitting keeps every answer given so far.
        if revisit:
            self.api.call(
                "PATCH", self.path(f"/discovery/questions/{question['question_id']}"), json=body
            )
        else:
            self.api.post(
                self.path("/discovery/answers"),
                {"answers": [{"question_id": question["question_id"], **body}]},
            )

    def more_questions(self, message: str) -> None:
        self.say("Preparing questions. An AI call can take several minutes...")
        result = self.api.post(self.path("/discovery/turns"), {"user_message": message} if message else {})
        summary = result["turn"].get("assistant_summary")
        if summary:
            self.say(summary)
        for warning in [*result.get("warnings", []), *result.get("outstanding_blockers", [])]:
            self.say(f"  note: {warning}")
        if not result["turn"].get("questions"):
            self.say("No new questions.")
            self.choose("Then:", [("on", "Continue")])

    def approve_assumptions(self) -> None:
        items = [
            i
            for i in self.api.get(self.path("/knowledge"))
            if i.get("provenance") in ("working_assumption", "ai_recommendation")
        ]
        if not items:
            self.say("There are no assumptions waiting for approval.")
            return
        for item in items:
            self.say(f"  {item['ref_code']}: {item['title']}")
            self.say(f"    {item.get('description', '')}")
        if self.typed("approve", "Approving turns these assumptions into agreed requirements."):
            self.api.post(
                self.path("/readiness/approve-assumptions"),
                {"item_ids": [i["knowledge_id"] for i in items]},
            )

    # -- planning -----------------------------------------------------------

    def generate_plan(self) -> None:
        self.say("Generating the plan. This can take several minutes...")
        plan = self.api.post(self.path("/plans/generate"))
        self.say(f"Plan v{plan['version_number']} is ready for review.")

    def show_plan(self, plan: dict[str, Any]) -> None:
        snapshot = plan["snapshot"]
        self.say()
        self.say(f"=== Plan v{plan['version_number']} ({plan['status']}) ===")
        self.say(snapshot.get("executive_summary", ""))
        for key, title in (
            ("objectives", "Objectives"),
            ("mvp_scope", "In the first release"),
            ("out_of_scope", "Out of scope"),
            ("tech_stack", "Technology"),
            ("security_controls", "Security controls"),
            ("definition_of_done", "Definition of done"),
        ):
            if snapshot.get(key):
                self.say(f"\n{title}:")
                for entry in snapshot[key]:
                    self.say(f"  - {entry}")
        for key, title in (("architecture_overview", "Architecture"), ("testing_strategy", "Testing")):
            if snapshot.get(key):
                self.say(f"\n{title}: {snapshot[key]}")
        if snapshot.get("risks"):
            self.say("\nRisks:")
            for risk in snapshot["risks"]:
                self.say(f"  - {', '.join(str(v) for v in risk.values())}")
        wanted = set(plan.get("work_item_ids") or [])
        items = [i for i in self.api.get(self.path("/work-items")) if i["work_item_id"] in wanted]
        if items:
            self.say("\nWork items (their commands run automatically during tasks):")
            for item in items:
                self.say(f"  {item['ref_code']} [{item['item_type']}] {item['title']}")

    def draft(self, plan: dict[str, Any]) -> None:
        self.show_plan(plan)
        provenance = plan.get("generation_provenance") or {}
        mode = provenance.get("mode") or self.api.get(self.path())["ai_mode"]
        if mode == "AI_DRIVEN":
            return self.reviewed_draft(plan)
        picked = self.choose("This plan:", [("approve", "Approve it"), ("new", "Generate a new plan")])
        if picked == "new":
            self.generate_plan()
        else:
            self.approve(plan)

    def reviewed_draft(self, plan: dict[str, Any]) -> None:
        """AI plans need a passing independent review before they can be approved."""
        reviews = self.api.get(self.path("/semantic-reviews"), plan_version_id=plan["plan_version_id"])["reviews"]
        review = max(reviews, key=lambda r: r.get("created_at", ""), default=None)
        if review is None or review["status"] in ("CANCELLED", "INVALIDATED", "SUPERSEDED"):
            picked = self.choose(
                "This plan needs an independent review before approval.",
                [("review", "Request the review"), ("new", "Generate a new plan")],
            )
            return self.request_review(plan) if picked == "review" else self.generate_plan()
        if review["status"] in _REVIEW_WAITING:
            review = self.wait_for_review(review["review_id"])

        detail = self.api.get(self.path(f"/semantic-reviews/{review['review_id']}"))
        review = detail["review"]
        self.say()
        self.say(
            f"Review: {review['status']} / {review['outcome']}"
            f" by {review.get('reviewer_provider') or 'unknown'} {review.get('reviewer_model') or ''}"
        )
        for finding in detail["findings"]:
            self.say(f"  [{finding['severity']}] {finding['requirement_ref']}: {finding['description']}")
            if finding.get("corrective_action"):
                self.say(f"      fix: {finding['corrective_action']}")
        options: list[tuple[str, str]] = []
        if detail["approval_eligible"] and review["outcome"] in _PASSING:
            options.append(("approve", "Approve the plan"))
        else:
            for reason in detail["approval_eligibility"]["blocking_reasons"]:
                self.say(f"  cannot approve: {reason}")
            if review["outcome"] == "CORRECTIONS_REQUIRED":
                options.append(("correct", "Have the planner correct the findings"))
        options += [
            ("review", "Request another review"),
            ("new", "Generate a new plan"),
            ("providers", "Change trusted providers"),
        ]
        picked = self.choose("What next?", options)
        if picked == "approve":
            self.approve(plan)
        elif picked == "correct":
            self.say("Correcting the plan. This can take several minutes...")
            self.api.post(
                self.path(f"/semantic-reviews/{review['review_id']}/corrections"),
                headers={"Idempotency-Key": str(uuid.uuid4())},
            )
        elif picked == "review":
            self.request_review(plan)
        elif picked == "new":
            self.generate_plan()
        else:
            self.trust_providers()

    def request_review(self, plan: dict[str, Any]) -> None:
        review = self.api.post(
            self.path(f"/plans/{plan['plan_version_id']}/semantic-reviews"),
            {"idempotency_key": str(uuid.uuid4())},
        )["review"]
        self.wait_for_review(review["review_id"])

    def wait_for_review(self, review_id: str) -> dict[str, Any]:
        self.say("Waiting for the review (Ctrl+C leaves; the review is kept)...")
        while True:
            review = self.api.get(self.path(f"/semantic-reviews/{review_id}"))["review"]
            if review["status"] not in _REVIEW_WAITING:
                return review
            self.sleep(3)

    def approve(self, plan: dict[str, Any]) -> None:
        body: dict[str, Any] = {}
        spending = plan["snapshot"].get("expenditure_items")
        if spending:
            self.say("This plan includes spending:")
            for item in spending:
                self.say(f"  - {', '.join(str(v) for v in item.values())}")
            if not self.typed("spend", "You must approve the spending separately."):
                return
            body["expenditure_approved"] = True
        if self.typed("approve", f"Approving freezes plan v{plan['version_number']}."):
            self.api.post(self.path(f"/plans/{plan['plan_version_id']}/approve"), body)
            self.say("Plan approved.")

    def publish(self, plan: dict[str, Any]) -> None:
        self.choose(
            f"Plan v{plan['version_number']} is approved.",
            [("publish", "Publish its work items to the board")],
        )
        result = self.api.post(self.path(f"/plans/{plan['plan_version_id']}/publish"))
        self.say(f"Published {result.get('kanban_tasks_created', 0)} task(s).")

    def authorize(self, plan: dict[str, Any]) -> None:
        self.choose(
            "The backlog is published but development is not authorized.",
            [("go", "Review authorization")],
        )
        if self.typed(
            "authorize",
            "Authorizing lets agents change code in this repository when you start tasks. "
            "Verification commands from the plan run automatically.",
        ):
            self.api.post(self.path(f"/plans/{plan['plan_version_id']}/authorize"))
            self.say("Development authorized.")

    # -- execution ----------------------------------------------------------

    def tasks(self) -> list[dict[str, Any]]:
        return [
            t
            for t in self.api.get("/api/tasks")
            if t.get("project_id") == self.project_id and t.get("work_item_type") != "project_setup"
        ]

    def execution(self) -> None:
        tasks = self.tasks()
        counts: dict[str, int] = {}
        for task in tasks:
            counts[task["status"]] = counts.get(task["status"], 0) + 1
        self.say()
        self.say("Board: " + (", ".join(f"{n} {s}" for s, n in counts.items()) or "no tasks"))

        finished = {
            key for t in tasks if t["status"] == "Done" for key in (t.get("ref_code"), t.get("work_item_id"))
        }
        known = {key for t in tasks for key in (t.get("ref_code"), t.get("work_item_id"))}
        review = [t for t in tasks if t["status"] == "Review"]
        asking = [
            t
            for t in tasks
            if t["status"] == "Backlog" and (t.get("backlog_review") or {}).get("questions")
            and t.get("readiness") == "needs_clarification"
        ]
        active = [t for t in tasks if t["status"] in _ACTIVE]
        startable = [
            t
            for t in tasks
            if t["status"] in ("Backlog", "Failed")
            and t not in asking
            and not [d for d in t.get("dependency_refs") or [] if d in known and d not in finished]
        ]
        options: list[tuple[str, str]] = []
        if review:
            options.append(("review", f"Review {len(review)} finished task(s)"))
        if asking:
            options.append(("questions", f"Answer questions on {len(asking)} task(s)"))
        if active:
            options.append(("watch", f"Watch {len(active)} running task(s)"))
        if startable:
            options.append(("start", f"Start a task ({len(startable)} available)"))
        options += [("log", "Read a task's log"), ("refresh", "Refresh")]
        picked = self.choose("What next?", options)
        if picked == "review":
            self.review_task(review[0])
        elif picked == "questions":
            self.clarify(asking[0])
        elif picked == "watch":
            self.watch()
        elif picked == "start":
            self.start_task(startable)
        elif picked == "log" and tasks:
            self.show_log(self.pick_task(tasks))

    def pick_task(self, tasks: list[dict[str, Any]]) -> dict[str, Any]:
        options = [
            (t["task_id"], f"{t.get('ref_code') or ''} {t['title']} [{t['status']}]".strip()) for t in tasks
        ]
        picked = self.choose("Which task?", options)
        return next(t for t in tasks if t["task_id"] == picked)

    def start_task(self, startable: list[dict[str, Any]]) -> None:
        task = self.pick_task(startable)
        self.say(task.get("description", ""))
        if not self.confirm("Start this task?"):
            return
        self.api.call("PATCH", f"/api/tasks/{task['task_id']}", json={"status": "Running"})
        self.watch()

    def show_log(self, task: dict[str, Any], limit: int = 40) -> None:
        logs = self.api.get(f"/api/tasks/{task['task_id']}/logs", limit=2000)["logs"]
        for entry in logs[-limit:]:
            self.say(f"  {entry.get('provider', '')}: {entry.get('text', '')}")
        if not logs:
            self.say("  No log yet.")

    def watch(self) -> None:
        self.say("Watching (Ctrl+C returns to the menu)...")
        seen: set[str] = set()
        watched: set[str] = set()
        try:
            while True:
                tasks = self.tasks()
                active = [t for t in tasks if t["status"] in _ACTIVE]
                watched.update(t["task_id"] for t in active)
                for task in tasks:
                    if task["task_id"] not in watched:
                        continue
                    for entry in self.api.get(f"/api/tasks/{task['task_id']}/logs", limit=2000)["logs"]:
                        key = entry.get("log_id") or f"{entry.get('ts')}{entry.get('text')}"
                        if key not in seen:
                            seen.add(key)
                            self.say(f"  {task.get('ref_code') or ''} {entry.get('text', '')}")
                if not active:
                    break
                self.sleep(2)
        except KeyboardInterrupt:
            self.say("Stopped watching; tasks keep running.")
            return
        for task in tasks:
            if task["task_id"] in watched:
                self.say(f"{task.get('ref_code') or task['title']}: {task['status']}")

    def review_task(self, task: dict[str, Any]) -> None:
        self.say()
        self.say(f"Awaiting your review: {task['title']}")
        self.show_log(task)
        self.say(f"Check the changes in {self.root} before approving.")
        picked = self.choose(
            "This task:",
            [("later", "Decide later"), ("approve", "Approve"), ("reject", "Reject"), ("more", "Show the full log")],
        )
        if picked == "approve" and self.typed("approve", "Approving marks the task done."):
            self.api.post(f"/api/tasks/{task['task_id']}/approve")
            self.sleep(1)
        elif picked == "reject" and self.typed("reject", "Rejecting marks the task failed."):
            self.api.post(f"/api/runs/{task['run_id']}/review", {"decision": False})
            self.sleep(1)
        elif picked == "more":
            self.show_log(task, limit=2000)

    def clarify(self, task: dict[str, Any]) -> None:
        self.say()
        self.say(f"Questions about: {task['title']}")
        answers = []
        for question in task["backlog_review"]["questions"]:
            self.say(f"\n{question}")
            reply = self.ask("Answer (Enter to skip)")
            if reply:
                answers.append({"question": question, "answer": reply})
        if answers:
            self.api.post(f"/api/tasks/{task['task_id']}/clarify", {"question_answers": answers})
            self.say("Sent. DAGGER is re-checking the task.")


def _numbers(reply: str, count: int) -> list[int]:
    """Zero-based picks from '1,3', or nothing when the reply is free text."""
    parts = [p.strip() for p in reply.split(",") if p.strip()]
    if not parts or not all(p.isdigit() and 1 <= int(p) <= count for p in parts):
        return []
    return list(dict.fromkeys(int(p) - 1 for p in parts))


def run_chat(
    project: Path,
    free_port: Callable[[], int],
    *,
    ask: Callable[[str], str],
    ask_secret: Callable[[str], str],
    say: Callable[[str], None],
) -> None:
    """Connect to (or start) this project's DAGGER and hold the conversation."""
    with connect(project, free_port) as (client, owns_server):
        chat = Chat(Api(client), project, ask=ask, ask_secret=ask_secret, say=say, owns_server=owns_server)
        while True:
            try:
                chat.run()
            except (KeyboardInterrupt, typer.Abort):
                say("\nLeft the chat. Run `dagger chat` to resume.")
            running = [t for t in chat.tasks() if t["status"] in _ACTIVE] if chat.project_id else []
            if not (owns_server and running):
                return
            say(
                f"{len(running)} task(s) are still running. Leaving interrupts them; "
                "DAGGER recovers them the next time it starts."
            )
            if ask("Type 'stop' to leave anyway, or press Enter to go back").strip().lower() == "stop":
                return
