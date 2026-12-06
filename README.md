# ZEA

## Incident timeline UI

The Next.js UI lives in `frontend/` and reads the FastAPI event log on the
server, so the browser does not need direct API access or a CORS configuration.
The default API URL is `http://127.0.0.1:8000`; override it with
`ZEA_API_URL` if the backend is listening elsewhere.

### Run on Windows (PowerShell)

1. In **Window A**, start the local PostgreSQL container and backend:

   ```powershell
   Set-Location C:\ZEA\backend
   docker compose up -d db
   .\.venv\Scripts\Activate.ps1
   uvicorn app.main:app --reload
   ```

2. In **Window B**, start the UI:

   ```powershell
   Set-Location C:\ZEA\frontend
   $env:ZEA_API_URL = "http://127.0.0.1:8000"
   npm run dev
   ```

   The environment variable is optional when using the default API address.
   Open `http://127.0.0.1:3000`. The initial incident ID is
   `alert-b109376fa6d19244`; enter another ID in the form to load its timeline.
   Stop the development server with `Ctrl+C` in Window B.

The timeline shows the incident's events newest first by default, with a
selector to switch to oldest first; the selected order is preserved in the
URL. It also shows the current phase from the latest state transition,
epistemic status, and event payload details including verification reports
and patch diffs when present. Payload text is rendered as ordinary React text.
If the backend is unavailable, the UI shows the API error rather than hiding
it.

The selected incident also has **Investigate and propose patch** and **Verify
existing patch** actions. The website sends actions through same-origin Next.js
routes; the FastAPI backend records their start and outcome in the append-only
event log and runs the existing flow after returning the response. The page
polls recorded events while an action runs, so verification progress and
results appear without keeping a long request open. Investigation remains
read-only against the shop repository. Verification uses the sandbox, and
automated success still stops at the human approval phase. After a successful
verification, **Approve patch and create pull request** asks for confirmation.
Set `GITHUB_TOKEN` in `backend/.env` with permission to write contents and open
pull requests for the shop repository; its `origin` must point to GitHub. ZEA
checks the configured repository's default branch, creates an incident branch,
and revalidates the verified patch and source fingerprints before applying it.
It then rebuilds and health-checks only the local `checkout` Compose service.
When healthy, ZEA pushes only the verified files, opens or reuses the GitHub
pull request, and advances through `RESOLVE` to `REPORT`. The handoff report is
built from recorded event facts, including the diagnosis, evidence references,
verification gaps, local checkout health, and pull request. Branch-preparation
errors leave the incident awaiting approval; if the local health check or PR
publishing fails after application, the incident remains in `RESOLVE` and the
action can be retried without applying the patch a second time. Failed
verification or changed source files block application or publishing. All
outcomes are recorded as append-only events. ZEA does not deploy to production;
a human reviews and merges the pull request through the normal workflow.
If a firing alert has a previously verified, approved, and applied patch that
has not deployed successfully, **Redeploy previously approved fix** appears only
while the source still contains that patch. A fresh confirmation records a
separate deployment approval, then rebuilds and health-checks the local
`checkout` service without applying any newer unverified patch. A healthy
container does not by itself mean the alert has resolved.
Repeated alerts with the same fingerprint stay on one incident timeline. If
that alert resolves and later fires again after an investigation has reached
human approval, the website allows a fresh manual investigation cycle. The
new cycle uses its own alert and gathered evidence while preserving previous
findings in the timeline.
