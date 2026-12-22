# Project Lifecycle REST API Reference

All endpoints are defined in `src/dagger/server_project.py` and mounted in `src/dagger/server.py` under `127.0.0.1` loopback binding and Host validation. All `/api/*` routes except `GET /api/auth/session` require `X-Dagger-Token`, a Bearer token, or the HttpOnly `dagger_session` cookie. The browser obtains that cookie through a same-origin fetch to `/api/auth/session`; mutating requests require same-origin Origin/Referer when supplied. WebSocket connections also require a valid token and same-origin Origin when supplied.

The shared local API token identifies an authenticated API client, not a human-versus-agent role. Approval audit events use the server-derived actor `authenticated_api_client`; this is not proof of human approval.

## Projects & Setup
- `GET /api/projects` — List projects (`200`)
- `POST /api/projects` — Create project in any of 5 `setup_mode`s (`201`)
- `GET /api/projects/{project_id}` — Get project (`200` / `404`)
- `GET /api/projects/{project_id}/overview` — Get `ProjectOverviewSummary` (`200`)
- `POST /api/projects/{project_id}/setup/reopen` — Reopen setup (`200` / `409` if active)
- `PATCH /api/projects/{project_id}/setup` — Update setup lifecycle status (`200`)

## Guided Discovery & Readiness
- `GET /api/projects/{project_id}/discovery` — Get turns, questions, and readiness (`200`)
- `POST /api/projects/{project_id}/discovery/turns` — Generate the next questions from the deterministic discovery-topic catalog (`200`; not currently model-driven)
- `POST /api/projects/{project_id}/discovery/answers` — Submit answers/dispositions (`200`)
- `PATCH /api/projects/{project_id}/discovery/questions/{question_id}` — Edit answer & surface invalidations (`200`)
- `GET /api/projects/{project_id}/readiness` — Get `ReadinessAssessment` (`200`)
- `POST /api/projects/{project_id}/readiness/approve-assumptions` — Approve documented assumptions (`200`)

## Knowledge Model
- `GET /api/projects/{project_id}/knowledge` — List `KnowledgeItem`s (`?kind=`) (`200`)
- `POST /api/projects/{project_id}/knowledge` — Create knowledge item (`201`)
- `PATCH /api/projects/{project_id}/knowledge/{item_id}` — Update knowledge item (`200`)
- `GET /api/projects/{project_id}/knowledge/contradictions` — Check contradictions (`200`)

## Planning & Immutable Versions
- `POST /api/projects/{project_id}/plans/generate` — Generate draft `PlanVersion` (`200`)
- `GET /api/projects/{project_id}/plans` — List plan versions (`200`)
- `PATCH /api/projects/{project_id}/plans/{plan_version_id}` — Edit draft (`200` / `409` if immutable)
- `POST /api/projects/{project_id}/plans/{plan_version_id}/approve` — Approve plan (`200` / `409`)
- `POST /api/projects/{project_id}/plans/{plan_version_id}/publish` — Idempotent transactional publish (`200` / `409`)
- `POST /api/projects/{project_id}/plans/{plan_version_id}/authorize` — Authorize development (`200` / `409`)
- `POST /api/projects/{project_id}/plans/{plan_version_id}/approve-and-start` — Combined Approve + Publish + Authorize (`200` / `409`)
- `GET /api/projects/{project_id}/plans/{plan_version_id}/export` — Export plan (`200`)

## Backlog Hierarchy & Sprints
- `GET /api/projects/{project_id}/backlog/tree` — Hierarchical `BacklogTreeNode[]` (`200`)
- `GET /api/projects/{project_id}/work-items` — List work items (`200`)
- `POST /api/projects/{project_id}/work-items` — Create work item (`201`)
- `PATCH /api/projects/{project_id}/work-items/{work_item_id}` — Update work item (`200`)
- `GET /api/projects/{project_id}/sprints` — List sprints (`200`)
- `POST /api/projects/{project_id}/sprints` — Create sprint (`201`)
- `PATCH /api/projects/{project_id}/sprints/{sprint_id}` — Update sprint (`200`)
- `POST /api/projects/{project_id}/sprints/reorder` — Reorder sprints (`200`)
- `POST /api/projects/{project_id}/work-items/{work_item_id}/move-sprint` — Move item between sprints (`200`)
- `POST /api/projects/{project_id}/sprints/{sprint_id}/split` — Split sprint (`200`)
- `POST /api/projects/{project_id}/sprints/merge` — Merge draft sprints (`200`)
- `POST /api/projects/{project_id}/sprints/{sprint_id}/transition` — Transition sprint state (`200` / `409`)

## User Decisions, Change Requests & Activity
- `GET /api/decisions` — Cross-project decisions inbox (`?project_id=&status=`) (`200`)
- `POST /api/projects/{project_id}/decisions` — Create decision (`201`)
- `POST /api/decisions/{decision_id}/resolve` — Resolve decision (`200`)
- `GET /api/projects/{project_id}/change-requests` — List CRs (`200`)
- `POST /api/projects/{project_id}/change-requests` — Create CR (`201`)
- `POST /api/projects/{project_id}/change-requests/{cr_id}/assess` — Assess CR impact (`200`)
- `POST /api/projects/{project_id}/change-requests/{cr_id}/approve` — Approve CR (`200`)
- `POST /api/projects/{project_id}/change-requests/{cr_id}/apply` — Apply CR transactionally (`200`)
- `POST /api/projects/{project_id}/change-requests/{cr_id}/defer` — Defer CR (`200`)
- `GET /api/projects/{project_id}/activity` — List redacted audit events (`200`)

## Authorization Guards
`POST /api/run`, `POST /api/tasks` (`auto_start=True`), and `PATCH /api/tasks/{task_id}` return `403 Forbidden` if `is_task_development_authorized(task_id)` is `False` (including all `project_setup` cards).
