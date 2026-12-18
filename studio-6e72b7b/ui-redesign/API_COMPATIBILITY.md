# API compatibility

The connected adapter is same-origin and uses the existing in-memory bearer key and JSON contract at loopback port 19001. GET responses are treated as data. Artifact text, proofs and messages are presented as text, with no HTML interpretation. No shell operations or extra backend endpoints are introduced.

| Studio feature | Existing contract |
| --- | --- |
| Overview, monitoring, projects, workflow, roles and events | `GET /api/overview?project=<id>`. Uses projects, jobs, events, actors, active_summary, resources, human_interventions, modes, imports and role_models. |
| Staged repository list | Overview's `imports` field. The dedicated `GET /api/imports` has the same manifest shape. |
| Virtual Office | Overview's authenticated `actors` and `active_summary`. Their state vocabulary is compatible with the existing Star Office adapter at `GET /agents` and `GET /status`. |
| New and imported projects | `POST /api/intake` with project, title, brief, model, orchestration_mode, execution_mode, optional source and explicit relative file list. |
| Start, pause, resume and cancel | `POST /api/control` with project, action and optional task. Start maps to `submit`. |
| Execution mode | `POST /api/execution-mode` with project, execution_mode and reviewer. Existing server revalidation rules apply. |
| Per-role model | `POST /api/role-model` with project, role, model and reviewer. |
| Independent unittest specification | `POST /api/test-spec` with project, test_spec and reviewer. |
| Checkpoint continuation | `POST /api/continue` with project, new_project, reviewer and model. The UI explicitly sends `submit: false` to allow inspection before start. |
| Handoff, source text and diff | `GET /api/artifact`, `GET /api/file`, `GET /api/diff` with project, role and SHA-256. Source preview also supplies the backend-bound file name. |
| Independent test receipts | `GET /api/verifications` with project and candidate SHA-256. Inline receipts from overview can be shown if the receipt endpoint is temporarily unavailable. |
| Exact approval and release review | `POST /api/approve` with project, role, reviewer and SHA-256. Developer review also requires a passing evidence SHA-256. Release means a local candidate only. |
| Download | `GET /api/package` with project, role and SHA-256. Responds with the existing backend-verified ZIP. Mock downloads are labeled text fixtures. |

## Data availability

- The backend provides detailed stage status for the selected project. Portfolio totals are based on observed projects and cached stage outcomes. Projects without sufficient status data appear as unknown. The UI does not fan out across every project on each poll.
- QA acceptance specification appears between Architecture and Development. When there is no separate backend job, the UI reflects the reported bound or frozen specification and shows its evidence. A bound specification alone carries no test-pass claim.
- CPU, RAM, GPU compute and VRAM occupancy are separate metrics. Connected charts show only samples received in the current tab. Service probes, throughput, elapsed times and request totals are unknown when the API does not supply enough data. Stage-local counts are labeled separately from model residency.
- The browser tests use a synthetic adapter and one intercepted same-origin contract assertion. Actual credentials and the live API were outside the test scope. The endpoint map was derived from the checked-out Python route definitions and dashboard client.
