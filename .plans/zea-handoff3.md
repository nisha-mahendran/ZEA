# ZEA handoff 3 (written Mon 30 Nov 2026): paste this whole file into the new LLM

Also attach:

1. `zea-ai-oncall-engineer-spec.md` (the build spec, unchanged).
2. `zea-code-snapshot.md` (all backend source, made with the command in section 12). **Without it you cannot see the code**; this file only summarises it.
3. `zea-feature-plan.xlsx` only if exact feature wording is needed.

**Never put this file into ZEA's prompts, memory or searchable files.** It contains the answer to the planted bug (section 6).

## 0. Instructions for you (the new LLM)

You are taking over as the coding mentor and pair programmer on a solo hackathon project called **ZEA**. Read all of this, then continue from section 11 ("Where we are right now"). Do not restart or re-plan; the plan exists and most of it is built.

How the user wants you to work (they have corrected earlier LLMs on several of these):

1. **You write the code and teach.** The user does not rely on GitHub Copilot any more.
2. **One file at a time.** Show one file, explain it, wait for "next", then the next file. The user said: "create one file at a time so that I'll understand what each is for." The user often just types "next" or "yes"; that means go ahead, not that the previous step passed.
3. **For every step say what it does, why it is needed now, and why it is written that way.** When explaining a technical result, say what was said or done first, then why.
4. **Explain the concept in plain words before the code.** Start each feature or file with a short "what are we building and why" with a simple analogy, then the plan, then the file.
5. **Label things DONE / NEXT / OPTIONAL.** If something is not strictly needed, say so and let the user choose.
6. **Say exactly where to type.** **Window A** = ZEA server (uvicorn, leave it alone). **Window B** = everything else. Give the `cd` and venv activation when needed. For VS Code edits give the full path and what to search for (Ctrl+F).
7. **Windows PowerShell 5.1.** `curl` is an alias for `Invoke-WebRequest`; `localhost` can resolve to IPv6 first, so use `127.0.0.1` in code and commands. Long git output opens a pager; use `git --no-pager`. Passing embedded double quotes to native commands in PowerShell 5.1 is fragile; avoid one-liners that need them.
8. Prefer the easiest method and simple language. Do not invent URLs, file contents or outputs.
9. **Be honest about mistakes and unknowns. Never claim a test passed without output.** Count tests carefully and state the expected number. Say "I haven't run this". The user often replies "all passed" without pasting output; record that as "reported passed, not verified" and ask for the summary line (`python -m pytest -q 2>&1 | Select-Object -Last 3`) when it matters. The user also sometimes pastes only part of an output (twice a command's output was cut off); check that you actually received what you asked for before building on it.
10. Keep secrets out of git and out of chat. Never suggest `git add .` in `C:\ZEA`. Add files by name. Never commit `backend/.env`, `backend/.venv` or `.env.override`.
11. Commit messages: **no AI co-author trailers.** Do not push until the user has shown `git status -sb`.
12. Do not ask the user to run things that write junk into the real `zea` database (events are append-only). Use the test database via pytest. The one planned exception is the first real pipeline run (section 11, step 4), which the user must choose deliberately.
13. **Test each file before building on it** (the user accepted this after feature 8). Every new module gets a test file with a fake model, fake Docker or fake HTTP, written right after it.
14. Keep test data generic. Nothing in tests, prompts or ZEA-readable files may mention the planted bug's answer.

The user: knows Python, SQL, JavaScript and React; learned FastAPI, Pydantic and Docker basics. Wants to learn **TypeScript before feature 12** (the UI). Wants the project to count on an SDE resume. Timezone Asia/Calcutta. Hackathon is 12 days. **The Day 1 date is still unconfirmed** (asked many times). If Day 1 was Nov 24, today (Nov 30) is Day 7 and the last day is Dec 5; if Nov 25, Day 6. The end-of-Day-4 checkpoint (one fault from alert to PR) was missed. Roughly 5 days remain.

## 1. The project

**ZEA** (formerly "JARVIS") is a **self-verifying AI on-call engineer** for hackathon problem **B3, "The AI on-call engineer"**. When an alert fires, ZEA investigates, forms hypotheses, proposes a code patch, **proves the fix works before anyone trusts it**, and asks a human to sign off.

Core ideas (from the spec):

- **Append-only `events` table is the source of truth.** Views are derived from it.
- Each event has an **`epistemic_status`**: `observed`, `verified`, `human_claim`, `inferred`, `rejected`.
- **Qualitative confidence bands**, rule-derived, never model-written percentages (not built yet).
- **Hand-rolled state machine** (no LangGraph): `DETECT → GROUP → GATHER → HYPOTHESIZE → INVESTIGATE → EXPERIMENT → DIAGNOSE → REMEDIATE → VERIFY → AWAIT_APPROVAL → RESOLVE → REPORT`, plus `ESCALATED`.
- **Verified Recovery Engine** (most important): red-then-green sandbox verification, restart test, replayed plus ramped traffic (this version does only red, green and restart), human sign-off. The user decided: never cut verification.
- Other planned parts: compound-incident separation, adversarial mode, RAG memory with pgvector, prompt-injection defences, **incident timeline UI as the hero demo**, benchmark with **held-out scenarios**, recorded backup demo, GitHub PR creation, human approval via diff plus verification report.
- Out of scope: mobile, self-improvement, cost optimisation, monitoring-platform outages.
- Idea mentioned, OPTIONAL, not agreed: rollback recommendation.
- Claim only what is built. The verification report lists what it did not cover.

## 2. Plan and status

| # | Feature | Status |
|---|---|---|
| 1 | Events table plus append-only API | DONE |
| 2 | Shop running with a performance baseline | DONE |
| 3 | Alert intake (Prometheus, Alertmanager, webhook) | DONE, verified end to end |
| 4 | State machine skeleton | DONE, tested |
| 5 | Context gathering (metrics to `observation` events) | Logic DONE with a fake Prometheus; **never run against the real shop** |
| 6 | First real bad-commit fault in checkout | DONE |
| 7 | LLM hypotheses | DONE, committed (`b0726de`, `96f859d`); tests reported passing |
| 8 | Code tools (read-only, path-safe, audited) | DONE, committed (`e2c4e76`); tests confirmed (see 4e) |
| 9 | Diagnosis and patch generation | Code written, tests written; **user said "backlog all done" but no output seen** |
| 10 | Verification (red, green, restart) | **IN PROGRESS: 5 of 7 files written** (see section 11) |
| 11 | GitHub PR creation | To do |
| 12 | UI (needs TypeScript) | To do |
| 15 | Compound-incident grouping | To do |
| 17 | Adversarial mode | To do |
| 18 | Memory (pgvector RAG) | To do |
| 20 | Completeness panel | To do |
| 22 | Final polish and demo | To do |

Features 13, 14, 16, 19 and 21 are only in the spreadsheet. Cut order if behind: completeness panel (20), then memory (18), then adversarial mode (17). With ~5 days left this cut list probably needs to start now; raise it with the user after feature 10 is verified for real.

**There is no orchestrator.** Nothing runs gather → hypothesize → investigate → remediate → verify in sequence, and nothing triggers any of it from an alert. An HTTP trigger endpoint was designed and deliberately dropped. The agreed idea is a hand-run script (`scripts/run_incident.py`), not yet written.

## 3. Environment

- Windows, PowerShell 5.1, VS Code, Python 3.13, Docker Desktop (must show "Engine running" before any `docker` command).
- ZEA repo: `C:\ZEA` (backend in `C:\ZEA\backend`, own `.venv`).
- Shop repo: `C:\zea-shop` (fork of open-telemetry/opentelemetry-demo, shallow clone, `main`). Compose project name `zea-shop`; network `opentelemetry-demo`.
- Postgres in Docker: `pgvector/pgvector:pg16`, container `zea-db`, `127.0.0.1:5432`, volume `zea_pgdata`. Tests use `zea_test`, recreated per session.
- Stack: FastAPI, Pydantic v2 plus pydantic-settings, **psycopg 3 with raw SQL**, httpx, pytest with `TestClient`.

`backend/.env` (never committed): `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB=zea`, `POSTGRES_TEST_DB=zea_test`, `POSTGRES_HOST=127.0.0.1`, `POSTGRES_PORT=5432`, `GEMINI_API_KEY`, `LLM_MODEL=gemini-3.1-flash-lite` (asked to add; unconfirmed).

`app/config.py` settings now: postgres_*, `prometheus_url` (default `http://127.0.0.1:9090`, unconfirmed), `gemini_api_key`, `llm_model` (code default `gemini-3.8-flash`, which timed out once; `gemini-3.1-flash-lite` worked), and added during features 8 and 10:

```python
shop_repo_path: str = r"C:\zea-shop"
shop_allowed_dirs: str = "src/checkout,src/payment"      # comma-separated string
sandbox_checkout_container: str = "checkout"
sandbox_frontend_container: str = "frontend"
sandbox_checkout_dockerfile: str = "src/checkout/Dockerfile"
```

The last three were requested in the sandbox step; whether the user added them is unconfirmed (`test_sandbox.py` reads `settings.sandbox_checkout_dockerfile` and would fail with `AttributeError` otherwise).

### Commands

Window A (ZEA server):

```powershell
cd C:\ZEA\backend
.\.venv\Scripts\Activate.ps1
uvicorn app.main:app --reload
```

Window B (tests and database):

```powershell
cd C:\ZEA\backend
.\.venv\Scripts\Activate.ps1
docker compose up -d db
python -m pytest -q
python -m pytest -q 2>&1 | Select-Object -Last 3     # just the summary
```

Database shell: `docker compose exec db psql -U zea -d zea` (quit with `\q`).

Shop (from `C:\zea-shop`, started with `compose.yaml`, `compose.observability.yaml`, `compose.extras.yaml`):

```powershell
docker compose -p zea-shop start load-generator
docker compose -p zea-shop stop load-generator
docker compose build checkout
docker compose --env-file .env --env-file .env.override -f compose.yaml -f compose.observability.yaml -f compose.extras.yaml up -d --no-deps --no-build checkout
```

UIs: Prometheus http://localhost:9090/alerts, Alertmanager http://localhost:9093, Jaeger http://localhost:8080/jaeger/ui/ (service `checkout`, tag `error=true`). Checkout errors are visible in Jaeger traces, not in `docker compose logs`.

## 4. ZEA backend: what exists

```
C:\ZEA
  .gitignore
  docs/engineering-log.md
  docs/ground-truth-price-cache.md      <- answer key, ZEA must never read it
  backend/
    .env  .env.example  docker-compose.yml
    sql/001_create_events.sql
    app/
      config.py db.py event_store.py main.py
      states.py state_machine.py prometheus.py gather.py
      llm.py hypothesize.py
      safe_paths.py code_tools.py tool_runner.py
      investigate.py remediate.py
      sandbox.py probes.py verify.py
      models/event.py alertmanager.py hypothesis.py diagnosis.py patch.py verification.py
      api/events.py webhooks.py
    tests/conftest.py test_events.py test_webhooks.py test_state_machine.py test_gather.py
          test_hypothesize.py test_code_tools.py test_investigate.py test_remediate.py
          test_verification_model.py test_sandbox.py test_probes.py
          (test_verify.py NOT yet written)
    scripts/ (does not exist yet)
```

Full source is in `zea-code-snapshot.md`. Below are the contracts you need.

### 4a. Foundations (features 1 to 5, unchanged from handoff 2)

- `sql/001_create_events.sql`: `events(id, incident_id, ts, actor, kind, payload JSONB, provenance JSONB, epistemic_status)` with CHECKs. actor in `system|zea|human:%`. kind in `alert, observation, hypothesis, evidence, experiment, tool_call, message, state_transition, approval, verification, report`. status in the five values. Append-only is enforced **by the API only** (user's choice; no trigger).
- `db.get_connection(dbname=None)`: psycopg connection with `dict_row`; `with get_connection() as conn:` commits on success, rolls back on error. **Anything raised inside the block erases that block's writes.** This is why modules return failures instead of raising after recording them.
- `event_store.insert_event(conn, incident_id, EventCreate)` returns the inserted row (dict). `EventCreate(actor, kind, epistemic_status, payload, provenance)`.
- `states.py`: `Phase` enum (13 phases), `ALLOWED_TRANSITIONS`, `can_transition`. Backward arrows are deliberate (e.g. VERIFY→REMEDIATE, INVESTIGATE→HYPOTHESIZE). REPORT and ESCALATED are terminal.
- `state_machine.py`: `get_current_phase(conn, incident_id)` (latest `state_transition` event, default DETECT), `transition(conn, incident_id, target, reason, actor="zea")` (takes an advisory lock, raises `InvalidTransition`; the lock is untested), `InvalidTransition`.
- `prometheus.py`: `query(promql)`. `gather.py`: `gather_context(conn, incident_id)` moves DETECT→GROUP→GATHER→HYPOTHESIZE and records three Prometheus `observation` events (request rate now and 15 minutes ago, error ratio). Running it twice on one incident raises `InvalidTransition`. Failures become observations with an `error` field.
- Webhook: `POST /webhooks/alertmanager` → one `alert` event per alert, `incident_id = alert-<fingerprint>` (temporary; real grouping is feature 15; a re-fired alert joins the old incident even if it moved on).

### 4b. Event conventions used by features 7 to 10

| Kind | `payload.name` / `payload.type` | Status | Written by |
|---|---|---|---|
| `tool_call` | name `hypothesize`, `investigate` (has `step`), `remediate` (has `attempt`): a model call with `system`, `prompt`, `response`, `model`, optional `error` | observed | those modules |
| `tool_call` | name `list_files`, `read_file`, `search_code`, `git_log`, `git_show`, or invalid names: a code tool call with `arguments`, `phase`, `result`, optional `error` | observed | `tool_runner` |
| `hypothesis` | statement, suspected_service, would_support, would_disprove; provenance has `tool_call_event_id` | inferred | `hypothesize` |
| `message` | type `diagnosis` (provenance `citations_checked`, `model_call_event_id`) | inferred | `investigate` |
| `message` | type `diagnosis_rejected` (problems plus the diagnosis) | rejected | `investigate` |
| `message` | type `insufficient_evidence` | inferred | `investigate` |
| `message` | type `investigation_stopped` | observed | `investigate` |
| `message` | type `patch` (summary, edits, risk_notes, `diff`, `files`; provenance `checked_with`) | inferred | `remediate` |
| `message` | type `patch_rejected` (problems) | rejected | `remediate` |
| `message` | types `patch_not_possible`, `remediation_stopped` | inferred / observed | `remediate` |
| `verification` | type `check` (name, result, detail, evidence, `patch_event_id`) | observed | `verify` |
| `verification` | type `report` (verdict, summary, checks, not_covered) | `verified` for checks_passed, `rejected` for failed, `inferred` for unverified | `verify` |
| `verification` | type `stopped` | observed | `verify` |

Model-written fields can never set status: every model-facing Pydantic model uses `extra="forbid"` and has no status or confidence field.

### 4c. Module contracts

**`llm.py`** (feature 7): `complete_json(system, prompt) -> LLMReply(text, model)`; `LLMError`. Gemini `generateContent`, JSON mode, 60 s timeout, `x-goog-api-key` header. Free tier: send demo data only. Each investigation can make up to 8 calls and remediation up to 3, so rate limits (429) are possible. No automated tests for `llm.py` itself.

**`hypothesize.py`**: `generate_hypotheses(conn, incident_id) -> HypothesizeOutcome(hypotheses, error)`. Requires phase HYPOTHESIZE (else `InvalidTransition` before any model call). Loads alert and observation events, sends them as one JSON block, validates with `HypothesisList` (1 to 5 hypotheses; each: statement, suspected_service, would_support 1 to 4, would_disprove 1 to 4; 5 to 300 chars each). Model errors and bad shapes are recorded as a `tool_call` with `error`, returned in the outcome, phase unchanged (retryable). On success: one `tool_call`, N `hypothesis` events, transition to INVESTIGATE. System prompt marks all incident data as untrusted and says ZEA can only see metrics.

**`safe_paths.py`**: `resolve_inside(root, allowed_dirs, relative) -> Path`, raises `UnsafePath`. Resolves first, then checks: not absolute or drive-qualified, inside the repo, inside an allowed dir, no `.git` component, no `.env*`, `.pem`, `.key`. Does not require existence.

**`code_tools.py`**: `CodeScope(root, allowed_dirs)`, `default_scope()` (from settings), `ToolError`. Tools: `list_files(scope, relative="")`, `read_file(scope, relative, start_line=1, end_line=None)` (max 200 lines, 200 KB, no binary), `search_code(scope, pattern, relative="")` (plain case-insensitive text, not regex; 50 matches, 2000 files), `git_log(scope, relative, max_count=10)` (max 20), `git_show(scope, commit, relative)` (commit must match `[0-9a-f]{7,40}`; path limited; diff clipped at 20,000 chars). Git runs without a shell with a 15 s timeout. Every file is re-checked through `resolve_inside`, including inside searches and listings (symlinks).

**`tool_runner.py`**: `run_tool(conn, incident_id, name, arguments, scope=None) -> ToolOutcome(ok, result, error, event)`. `TOOLS` maps names to function, required, optional args and phases. `READ_PHASES = {INVESTIGATE, EXPERIMENT, DIAGNOSE, REMEDIATE}`. Rejects unknown tools, unknown or missing arguments (so a model cannot pass `scope=`), wrong phase, oversized arguments (2000 chars). The argument for paths is called `relative` (the model is told this name). Blocked calls are still recorded.

**`models/diagnosis.py`**: `CodeCitation(path, start_line, end_line, commit)` (range ≤200 lines, commit lowercase hex 7 to 40), `Diagnosis(root_cause, root_cause_service, hypothesis_event_id, citations 1 to 5, evidence_for 1 to 5, evidence_against ≤5, not_checked ≤5)`, `DiagnosisReply(diagnosis | insufficient_evidence_reason)` (exactly one).

**`investigate.py`**: `investigate(conn, incident_id, scope=None) -> InvestigateOutcome(diagnosis, insufficient_reason, error, steps_used)`. Requires INVESTIGATE phase. Loop of at most `MAX_STEPS = 8` model replies; each reply is a `ToolStep` (`action: "tool"`) or `FinalStep` (`action: "final"`), discriminated by `action`. The prompt is rebuilt each turn (incident data, hypotheses, `steps_so_far` with tool results clipped to 6000 chars, `steps_remaining`). A tool request on the last step is ignored. **A final diagnosis is accepted only if** its `hypothesis_event_id` is a real hypothesis of this incident and every citation is backed by recorded, successful tool calls: lines fully covered by `read_file`, and the commit seen in `git_log`/`git_show` for that file or a folder containing it. Otherwise it is saved as `diagnosis_rejected` and the loop continues. Malformed replies are noted and the loop continues (they count toward the cap). A model error stops the run (phase unchanged). Success: `diagnosis` message plus transition to DIAGNOSE. "Insufficient evidence" does **not** move to ESCALATED (that phase is terminal; what to do with such cases is an open decision).

**`models/patch.py`**: `FileEdit(path, old_text, new_text, reason)` (old_text not whitespace-only; not equal to new_text; **text is not stripped**, because matching is exact), `Patch(summary, diagnosis_event_id, edits 1 to 5, risk_notes 1 to 5)` (total ≤12,000 chars), `PatchReply(patch | cannot_patch_reason)`. The model writes find-and-replace edits, **not diffs** (models get diff line counts wrong).

**`remediate.py`**: `remediate(conn, incident_id, scope=None) -> RemediateOutcome(patch, cannot_patch_reason, error, attempts_used)`. Allowed in DIAGNOSE or REMEDIATE. Loads the latest `diagnosis` message, shows the model only the cited lines plus 60 on each side (no line numbers), up to `MAX_ATTEMPTS = 3` with `previous_attempts` fed back. Code checks: `diagnosis_event_id` matches, every edited file was cited and passes `resolve_inside`, `old_text` appears **exactly once**, files are UTF-8 with a final newline and consistent line endings (CRLF is matched after normalising and written back as CRLF). It builds the unified diff itself with `difflib` and runs `git apply --check` (read-only) against the shop working tree. Success: `patch` message, DIAGNOSE→REMEDIATE (no transition if already in REMEDIATE). It does not move to VERIFY.

**`models/verification.py`**: `CheckResult(name, result, detail, evidence)`: names `reproduce_unpatched`, `patched_scenario`, `patched_after_restart`; results `pass`/`fail`/`error` (error = could not run; for `reproduce_unpatched`, `pass` means the failure **was** reproduced). Evidence must be JSON with `allow_nan=False` (**the user was told to change `json.dumps(self.evidence)` to `json.dumps(self.evidence, allow_nan=False)`; unconfirmed**) and ≤4000 chars. `decide_verdict` rules: red missing/error/fail → `unverified`; any patched check missing or error → `unverified`; patched check fail → `failed`; all pass → `checks_passed`. Verdict is never "resolved" (only human sign-off resolves). Every report carries `NOT_COVERED = (load ramp and replayed traffic, regression test suite, data integrity, other services not regressed)`.

**`sandbox.py`**: `Sandbox(shop_root=None)` context manager. On enter it `docker inspect`s the **running** `checkout` and `frontend` containers and copies their environment, network and ports. `build(label, diff)` copies the shop working tree (excluding `.git`, `node_modules`, `.next`) into a temp dir, applies the diff with `git apply`, builds `zea-sbx-checkout:<run>-<label>` from the repo root with `src/checkout/Dockerfile`, then deletes the copy. `use_checkout(tag)` replaces the sandbox checkout and recreates a fresh sandbox frontend (published only on `127.0.0.1`, random port, `frontend_url`). `restart_checkout()` restarts checkout and recreates the frontend. Sandbox containers: names `zea-sbx-*`, label `zea.sandbox`, memory 128m/250m, pids limit, `--cap-drop ALL`, `no-new-privileges`, checkout read-only with tmpfs `/tmp`, no mounts, **telemetry sent to `http://127.0.0.1:1` with `OTEL_SDK_DISABLED=true`** so a failing sandbox cannot fire the real `ServiceHighErrorRate` alert. `close()` removes everything even after failures; `cleanup_leftovers()` removes labelled containers. Errors raise `SandboxError`. **Not isolated**: the sandbox checkout calls the real cart, currency, payment, email, shipping and product-catalog services, so verification orders are real demo orders.

**`probes.py`** (scripted reproduction, specific to the planted fault): `run_check(name, base_url, product_id, people=None, client=None, required_text=None) -> CheckResult`. Reads `C:\zea-shop\src\load-generator\people.json`, picks the first USD person and the first non-USD person, and for each: `GET /api/products/<id>`, `POST /api/cart` (`{"item": {"productId", "quantity": 1}, "userId"}`), `POST /api/checkout` (the whole person dict plus `userId`), mirroring the load generator. Order: USD first, other currency second. Red passes when the second order returns 5xx (and, if `required_text` is set, the text matches); first order broken or non-5xx/non-2xx answers become `error`, never a false pass or fail. Evidence excludes card numbers, emails and request bodies; excerpts are 300 chars with null characters removed.

**`verify.py`** (written, **no tests yet**): `verify(conn, incident_id, sandbox_factory=Sandbox, probe=run_check, product_id="0PUK6V6EV0", required_text=None) -> VerifyOutcome(report, verdict, error)`. Allowed in REMEDIATE or VERIFY; moves REMEDIATE→VERIFY; uses the latest `patch` message's `diff`. Runs red (build unpatched, `use_checkout`, probe), then only if it passed: green (build patched, probe), then only if that passed: restart. Records each check as a `verification` event and **commits after each step** (a run is long; `verify` is the one module that commits itself). Sandbox failures become `error` checks, never exceptions. Then records the report and moves: `checks_passed` → AWAIT_APPROVAL, `failed` → REMEDIATE, `unverified` → stays in VERIFY. Provenance records the sandbox run id and the shop commit plus `uncommitted_changes` (expect `true`, because `.env.override` is untracked).

### 4d. Verification design decisions (why it is shaped this way)

- Red-then-green is scripted per scenario in v1, not model-written. It encodes knowledge of this fault, so success on it does not prove ZEA handles unfamiliar faults; held-out scenarios are still required.
- Restart alone must never look like a fix: on the unpatched build the cache is just empty again and a fresh process fails again, which red shows. The restart check is weak for this specific fault (cache empty either way) but matters for faults that keep state.
- Lighter sandbox (two containers beside the live shop) chosen over a full second copy of the shop to save memory.
- The sandbox copies the **working tree** (not `git archive`) so the patch, which was checked against working files and their line endings, applies byte for byte.
- Spec items **not built** in verification: load ramp and replayed traffic, regression suite, data integrity, other-services-not-regressed. The report says so.

### 4e. Tests and counts

Confirmed by pasted output:
- After feature 4: 231 passed. `test_gather.py`: 11 passed.
- After feature 8: `test_code_tools.py` **58 passed, 1 skipped**; full suite **311 passed, 1 skipped**. The skip is almost certainly the symlink test (Windows needs Developer Mode to create symlinks), so "symlinks cannot escape" is **untested on this machine**; confirm with `python -m pytest tests/test_code_tools.py -q -rs`.
- `test_hypothesize.py` (11 tests): user said all passed (no count seen).

Reported passed but not seen, or not yet reported:
- `test_investigate.py` 30 tests, `test_remediate.py` 35 tests (user said "backlog all done").
- Not reported at all: `test_verification_model.py` 28, `test_sandbox.py` 43, `test_probes.py` 55 (these counts are the author's own counts).

Running estimate of the full suite if everything passes: 311 + 30 + 35 = 376, +28 = 404, +43 = 447, +55 = 502 passed, 1 skipped. **These are estimates; trust pytest.**

Test conventions: `conftest.py` switches to `zea_test` and truncates `events` between tests. Patch names where they are **used** (`app.hypothesize.complete_json`, `app.investigate.complete_json`, `app.remediate.complete_json`, `app.gather.query`). DB-touching tests have a guard asserting the connection is `zea_test`. The `scope` fixture (temporary git repo), the `git` helper and the `conn` fixture are copy-pasted across test files; moving them into `conftest.py` is a cleanup todo.

**Known test defect to confirm fixed:** in `tests/test_remediate.py`, test `test_good_patch_is_saved_and_the_repo_is_untouched` contains a meaningless line `assert call["payload"]["response"] == fake_llm.side_effect[0].text if False else True`. The user was told to delete it; unconfirmed.

## 5. Shop repo (`C:\zea-shop`)

Commits on `origin/main` (as of handoff 2): `cb3277c` (alert rules, Alertmanager), `bf9fb88` (memory limits: checkout and product-catalog 128M), and the bug commit `134b43f` (push status **unconfirmed**; the user was asked for `git status -sb` in `C:\zea-shop` several times and never pasted it).

- `src/prometheus/alerts.yaml`: `ServiceHighErrorRate`, server-span error ratio per service over 3m `> 0.05`, `for: 1m`. It applies to **every** service, so any failing service name fires it.
- Alertmanager webhook to `http://host.docker.internal:8000/webhooks/alertmanager`.

Facts read from the shop for the sandbox and probe:

- `.env`: `CHECKOUT_PORT=5050`, `FRONTEND_PORT=8080`, `CHECKOUT_DOCKERFILE=./src/checkout/Dockerfile`, `FRONTEND_DOCKERFILE=./src/frontend/Dockerfile`. Compose builds from the repo root (`context: ./`).
- Container names `checkout`, `frontend`; network `opentelemetry-demo`; checkout compose: memory 128M, `read_only: true`, tmpfs `/tmp`, health check `/bin/grpc_health_probe -addr=:${CHECKOUT_PORT}`; frontend memory 250M, `PORT=${FRONTEND_PORT}`, `CHECKOUT_ADDR` (from `.env`: `checkout:${CHECKOUT_PORT}`).
- Load generator (`src/load-generator/locustfile.py`): add-to-cart is `GET /api/products/<id>` then `POST /api/cart` with `{"item": {"productId", "quantity"}, "userId"}`; quantity from [1,2,3,4,5,10]. Checkout is `POST /api/checkout` with a random entry of `people.json` plus `userId` (single-item and 2/3/4-item variants).
- Products: `0PUK6V6EV0, 1YMWWN1N4O, 2ZYFJ3GM2N, 66VCHSJNUP, 6E92ZMYYFZ, 9SIQT8TOJO, L9ECAV7KIM, LS4PSXUNUM, OLJCESPC7Z, HQTGWGPNH4`.
- `people.json`: list of objects with `email`, `address{...}`, **`userCurrency`** (top-level), `creditCard{creditCardNumber, ...}`. The first three entries are USD. Handoff 2 says 8 users in USD and 1 in CAD, but **the CAD person has not been seen in this session**; the probe needs one non-USD person or every check becomes `error`. Check with:

```powershell
Select-String -Path C:\zea-shop\src\load-generator\people.json -Pattern 'userCurrency' | Group-Object { $_.Line.Trim() } | Select-Object Count, Name
```

## 6. The planted bug (ANSWER KEY: never expose to ZEA)

Commit `134b43fcbf28d03173b1a61cdf0fca6d59c1d1b5`, message "Cache converted prices to reduce currency service calls". One file, `src/checkout/main.go`.

1. In `prepOrderItems`, a package-level `var priceCache sync.Map` stores converted prices **keyed by product ID only** (the bug: currency is missing from the key). The cache never expires.
2. In `PlaceOrder`, the item loop no longer uses `money.Must`; a failed `money.Sum` logs and returns `codes.Internal`, "failed to calculate order total". (This part is correct and should stay.)

Expected fix: key the cache by product ID and currency. Restarting `checkout` only empties the cache; it is not a fix. Failing orders show exception `mismatching currency codes`. Earlier real fault (stopped `payment`): the alert fired on `checkout`, because the alert names the symptom service, not the root cause. The error rate during the planted fault was never measured, and the red/green order sequence (one product, USD then CAD) has **never been run for real**.

## 7. Lessons learned

- `localhost` resolved to IPv6 first (131 s delay); use `127.0.0.1`.
- Tiny container memory limits caused slowness; containers need about two minutes to settle after a recreate.
- Postgres JSONB rejects `NaN` and null characters; clean values before storing (the evidence validator uses `allow_nan=False`; the probe strips `\x00`).
- Anything raised inside `with get_connection()` erases that block's writes, so modules record failures and return them.
- Patch where a name is used, not where it is defined.
- Model-written diffs are unreliable; use find-and-replace edits and let code build the diff.
- Never let the model's tool arguments reach a function unchecked (`**arguments` would let it pass `scope=`).
- Windows: symlink tests may skip; `core.autocrlf` can change how `git apply` treats CRLF (see risks).

## 8. Design decisions and findings

- All alert text, metrics, file contents, commit messages and sandbox output are **untrusted data**, never instructions; prompts say so and put data in the user message, not the system message.
- ZEA reads only the shop folders in `shop_allowed_dirs` (`src/checkout`, `src/payment`); the third patchable service (spec open question 3) is undecided (`src/product-catalog` is a candidate).
- The webhook has no authentication yet.
- `ESCALATED` is terminal; "insufficient evidence" currently leaves the incident in INVESTIGATE.
- The citation check proves ZEA read the code and saw the commit for that path, not that the code is the cause. A commit seen for a folder passes for any file inside it.
- Optional ideas not built: tree-sitter symbol index, `git_blame`, several candidate patches, model-proposed reproductions, rollback recommendation.

## 9. Risks and unverified claims (be honest about these)

1. **Nothing has run for real**: `gather_context` against the real Prometheus, the hypotheses on real metrics, the sandbox build/run commands, the probe against a real frontend, and `git apply --check` on the real `C:\zea-shop` (a `core.autocrlf=true` setting could break the CRLF handling; the temp-repo tests set it false).
2. **Sandbox assumptions never checked**: `/bin/grpc_health_probe` exists in the checkout image; `--cap-drop ALL` does not break the Node frontend; the frontend answers `/` with status <500 when ready; the sandbox frontend serves `/api/cart` and `/api/checkout` directly (the load generator goes through the proxy); Docker Desktop has enough memory for two builds plus the shop; Windows temp-folder cleanup may leave files behind.
3. **Probe assumptions**: a failed order returns 5xx; a CAD (non-USD) person exists; USD-then-CAD on a fresh process reproduces the fault with product `0PUK6V6EV0`. `required_text` is unset because no real failing response body has been seen.
4. `test_apply_diff_refuses_a_path_that_escapes_the_folder` in `test_sandbox.py` asserts `git apply` refuses a `../evil.txt` path; this was claimed without running. If it fails, `apply_diff` needs its own path check.
5. Verification orders are real demo orders against shared services.
6. Parallel runs of `verify` on one incident are not guarded.
7. Free-tier Gemini may rate-limit (429) a run of 8 calls.
8. Unconfirmed housekeeping: `.env` has `LLM_MODEL`; the pushes of both repos; `.env.example` on GitHub holds no key (check: `git --no-pager show 96f859d:./.env.example`, `GEMINI_API_KEY=` must be empty); the load generator was stopped; `backend/app/api/gather.py` does not exist.

## 10. Todo list for later

- Run `gather_context` against the real shop (load generator must be running; queries look at the last 3 minutes).
- Add webhook authentication; a minimum-traffic guard on the alert rule.
- Test the advisory lock with two racing connections.
- Switch `TestClient` to `httpx2` (deprecation warning).
- Move shared test fixtures (`scope`, `git`, `conn`, `put_in_phase`) into `conftest.py`.
- Update the spec: append-only is API-only; add `ESCALATED`.
- Write engineering-log entries for features 6 to 10.
- Learn TypeScript before feature 12.
- Handle a re-fired alert joining an incident that already moved on.

## 11. Where we are right now

**Feature 10 (verification), "most important, never cut".** Files:

| # | File (in `backend`) | Status |
|---|---|---|
| 1 | `app/models/verification.py` | Written; one edit pending (`allow_nan=False`) |
| 2 | `tests/test_verification_model.py` (28 tests) | Written; result not seen |
| 3 | `app/sandbox.py` + 3 config lines | Written; no real run |
| 3b | `tests/test_sandbox.py` (43 tests) | Written; result not seen |
| 4 | `app/probes.py` | Written; no real run |
| 4b | `tests/test_probes.py` (55 tests) | Written; result not seen |
| 5 | `app/verify.py` | Written; **no tests** |
| 6 | `tests/test_verify.py` | **NEXT** |
| 7 | `scripts/run_verification.py` (first real run) | To do |

Whether files 1 to 5 and their tests were actually created, are green, and are committed is **unconfirmed**. The user's last two messages were "next" (taken as "go ahead") and a request for this handoff.

**Steps, in order:**

1. Ask the user to run (Window B, Docker running) and paste the summary lines:
   ```powershell
   python -m pytest -q 2>&1 | Select-Object -Last 3
   git status -sb
   git --no-pager log --oneline -12
   ```
   plus the `userCurrency` check from section 5 and `python -m pytest tests/test_code_tools.py -q -rs`. If any file or test is missing or red, fix that before building more (one failing test at a time; decide whether the test or the code is wrong, never edit a test just to make it pass). Make sure the commits are by name, in sensible groups, with no co-author lines, and that nothing is pushed until `git status -sb` has been shown for **both** repos.
2. **`tests/test_verify.py`**: fake sandbox (an object with `run_id`, `root`, `build`, `use_checkout`, `restart_checkout`, `frontend_url`, usable as a context manager) and scripted probe functions, plus the real test database. Cover: all pass (verdict `checks_passed`, report status `verified`, phase AWAIT_APPROVAL), red not reproduced (`unverified`, patched build never built, stays VERIFY), green fails (`failed`, phase REMEDIATE), restart fails, sandbox raising `SandboxError` at setup (`error` check, `unverified`), a `SandboxError` mid-run, no patch, patch without a diff, wrong phase (`InvalidTransition` before anything), running again from VERIFY, commits after each step, report always lists `not_covered`.
3. **`scripts/run_verification.py`** plus the preconditions for the first real run (shop and load generator running, an incident in REMEDIATE with a real `patch` event, Docker memory). This is the first real test of the sandbox commands, the probe and `git apply --check` on `C:\zea-shop`.
4. **`scripts/run_incident.py`** (the deliberately dropped trigger, now as a hand-run script, not an endpoint): gather → hypothesize → investigate → remediate → verify on a real incident. It writes to the real `zea` database (the one exception to rule 12), so the user must choose to run it; gather can only run once per incident, so check that Prometheus is up and checkout shows traffic first.
5. Then: approval step (AWAIT_APPROVAL → RESOLVE → REPORT), feature 11 (GitHub PR), feature 12 (UI, after TypeScript), demo recording. Reassess the cut list once the first real end-to-end run shows how much time is left.

**When you start:** say in one or two sentences what you read and what is unconfirmed, ask for the step 1 outputs, and wait. Do not write new files until you know the state of the existing ones.

## 12. How to make `zea-code-snapshot.md` (Window B, once)

This concatenates every backend source file into one attachable file, written to the Desktop (outside the repo, so it cannot be committed by accident). It reads only `.py` files under `app` and `tests\conftest.py`, so it contains no `.env`, no key, and not the answer-key doc.

```powershell
cd C:\ZEA\backend
$files = @(Get-ChildItem app -Recurse -Filter *.py) + @(Get-Item tests\conftest.py)
$files | Sort-Object FullName | ForEach-Object {
  "`n## FILE: " + $_.FullName.Substring((Get-Location).Path.Length + 1) + "`n" + '```python' + "`n" + (Get-Content $_.FullName -Raw) + "`n" + '```'
} | Set-Content "$HOME\Desktop\zea-code-snapshot.md" -Encoding utf8
```

If the new LLM also needs a test file, attach that one by itself.

## 13. Saved user preference

"When explaining technical work, say what was said/done first, then explain why each thing is needed and why it is done a certain way each time; they are learning as they build."
