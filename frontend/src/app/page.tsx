import type { Metadata } from "next";
import { connection } from "next/server";
import { Suspense } from "react";
import AppHeader from "./AppHeader";
import IncidentActions from "./IncidentActions";
import IncidentProgress from "./IncidentProgress";
import {
  ActivityTimeline,
  AlertSummaryCard,
  DiagnosisCard,
  HypothesisCards,
  IncidentHandoffCard,
  IncidentTabs,
  ObservationCards,
  PatchReview,
  type IncidentEvent,
} from "./IncidentViews";

export const metadata: Metadata = {
  title: "Current incident · ZEA",
  description: "Current incident progress, evidence, activity, and patch review.",
};

const DEFAULT_INCIDENT_ID = "alert-b109376fa6d19244";

type EventResult =
  | { status: "loaded"; events: IncidentEvent[] }
  | { status: "empty" }
  | { status: "unavailable"; message: string };

type RedeployResult = { eligible: boolean; notice?: string };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function getPhase(events: IncidentEvent[]): string {
  const transitions = events.filter((event) => event.kind === "state_transition");
  const latest = transitions.at(-1);
  const phase = latest?.payload.to;
  return typeof phase === "string" ? phase : "DETECT";
}

function hasNewFiringEpisode(events: IncidentEvent[]): boolean {
  const alerts = events.filter((event) => event.kind === "alert");
  const latestAlert = alerts.at(-1);
  if (
    (latestAlert?.payload.status !== "firing" &&
      latestAlert?.payload.status !== "resolved") ||
    typeof latestAlert.payload.startsAt !== "string"
  ) {
    return false;
  }
  const hasFiringEvent = alerts.some(
    (event) =>
      event.payload.status === "firing" &&
      event.payload.startsAt === latestAlert.payload.startsAt,
  );
  if (!hasFiringEvent) return false;

  const cycles = events.filter(
    (event) =>
      event.kind === "message" &&
      event.payload.type === "investigation_cycle_started",
  );
  const latestCycle = cycles.at(-1);
  if (latestCycle) {
    const previousStart = latestCycle.payload.startsAt;
    return (
      typeof previousStart === "string" &&
      Date.parse(latestAlert.payload.startsAt) > Date.parse(previousStart)
    );
  }

  const approvals = events.filter(
    (event) =>
      event.kind === "state_transition" &&
      event.payload.to === "AWAIT_APPROVAL",
  );
  const lastApproval = approvals.at(-1);
  return (
    lastApproval !== undefined &&
    Date.parse(latestAlert.payload.startsAt) > Date.parse(lastApproval.ts)
  );
}

function getActiveAction(
  events: IncidentEvent[],
): {
  id: string;
  action: "investigate" | "reinvestigate" | "verify" | "apply" | "redeploy";
} | null {
  const lifecycleEvents = events.filter((event) => {
    const type = event.payload.type;
    return (
      event.kind === "message" &&
      (type === "action_started" ||
        type === "action_finished" ||
        type === "action_failed")
    );
  });
  const latest = lifecycleEvents.at(-1)?.payload;
  if (
    latest?.type !== "action_started" ||
    typeof latest.action_id !== "string" ||
    (latest.action !== "investigate" &&
      latest.action !== "reinvestigate" &&
      latest.action !== "verify" &&
      latest.action !== "apply" &&
      latest.action !== "redeploy")
  ) {
    return null;
  }
  return { id: latest.action_id, action: latest.action };
}

async function loadRedeployAvailability(
  incidentId: string,
): Promise<RedeployResult> {
  const baseUrl = (process.env.ZEA_API_URL || "http://127.0.0.1:8000").replace(
    /\/+$/,
    "",
  );
  try {
    const response = await fetch(
      `${baseUrl}/incidents/${encodeURIComponent(incidentId)}/actions/redeploy`,
      { cache: "no-store" },
    );
    if (!response.ok) {
      return {
        eligible: false,
        notice: `Could not check redeployment eligibility (HTTP ${response.status}).`,
      };
    }
    const data: unknown = await response.json();
    if (!isRecord(data) || typeof data.eligible !== "boolean") {
      return {
        eligible: false,
        notice: "The redeployment eligibility API returned an unexpected response.",
      };
    }
    if (
      !data.eligible &&
      typeof data.patch_event_id === "number" &&
      typeof data.reason === "string"
    ) {
      return {
        eligible: false,
        notice: `Cannot redeploy the previously approved patch: ${data.reason}`,
      };
    }
    return { eligible: data.eligible };
  } catch {
    return {
      eligible: false,
      notice: `Could not reach the ZEA API at ${baseUrl} to check redeployment eligibility.`,
    };
  }
}

async function loadEvents(incidentId: string): Promise<EventResult> {
  const baseUrl = (process.env.ZEA_API_URL || "http://127.0.0.1:8000").replace(
    /\/+$/,
    "",
  );

  try {
    const response = await fetch(
      `${baseUrl}/incidents/${encodeURIComponent(incidentId)}/events`,
      { cache: "no-store" },
    );
    if (!response.ok) {
      return {
        status: "unavailable",
        message: `The API returned HTTP ${response.status}. Check the backend and try again.`,
      };
    }
    const data: unknown = await response.json();
    if (!Array.isArray(data)) {
      return {
        status: "unavailable",
        message: "The events API returned an unexpected response.",
      };
    }
    if (data.length === 0) return { status: "empty" };
    return { status: "loaded", events: data as IncidentEvent[] };
  } catch {
    return {
      status: "unavailable",
      message: `Could not reach the ZEA API at ${baseUrl}. Start the backend or check ZEA_API_URL.`,
    };
  }
}

async function IncidentWorkspace({
  searchParams,
}: {
  searchParams: Promise<{
    incident_id?: string | string[];
    view?: string | string[];
  }>;
}) {
  await connection();
  const params = await searchParams;
  const rawId = Array.isArray(params.incident_id)
    ? params.incident_id[0]
    : params.incident_id;
  const rawView = Array.isArray(params.view) ? params.view[0] : params.view;
  const incidentId = rawId?.trim() || DEFAULT_INCIDENT_ID;
  const activeView = rawView === "patch" ? "patch" : "summary";
  const [result, redeploy] = await Promise.all([
    loadEvents(incidentId),
    loadRedeployAvailability(incidentId),
  ]);
  const events = result.status === "loaded" ? result.events : [];
  const phase = getPhase(events);
  const transitions = events
    .filter((event) => event.kind === "state_transition")
    .map((event) => ({
      from: event.payload.from,
      to: event.payload.to,
    }));
  const hasAlert = events.some((event) => event.kind === "alert");
  const latestCycleId =
    events
      .filter(
        (event) =>
          event.kind === "message" &&
          event.payload.type === "investigation_cycle_started",
      )
      .at(-1)?.id ?? 0;
  const currentPatches = events.filter(
    (event) =>
      event.kind === "message" &&
      event.id > latestCycleId &&
      event.payload.type === "patch" &&
      typeof event.payload.diff === "string" &&
      event.payload.diff.trim().length > 0,
  );
  const latestPatch = currentPatches.at(-1);
  const latestPatchReport = latestPatch
    ? events
        .filter(
          (event) =>
            event.kind === "verification" &&
            event.payload.type === "report" &&
            String(event.payload.patch_event_id) === String(latestPatch.id),
        )
        .at(-1)
    : undefined;
  const latestDiagnosis = events
    .filter(
      (event) =>
        event.kind === "message" &&
        event.id > latestCycleId &&
        event.payload.type === "diagnosis",
    )
    .at(-1);
  const latestPatchNotPossible = events
    .filter(
      (event) =>
        event.kind === "message" &&
        event.id > latestCycleId &&
        event.payload.type === "patch_not_possible",
    )
    .at(-1);
  const patchNotPossibleForCurrentDiagnosis =
    latestPatchNotPossible !== undefined &&
    (latestDiagnosis === undefined ||
      latestPatchNotPossible.id > latestDiagnosis.id) &&
    (latestPatch === undefined || latestPatchNotPossible.id > latestPatch.id);
  const reinvestigationRounds = events.filter(
    (event) =>
      event.kind === "message" &&
      event.id > latestCycleId &&
      event.payload.type === "reinvestigation_started",
  ).length;
  const handoffReport = events
    .filter(
      (event) =>
        event.kind === "report" && event.payload.type === "incident_handoff",
    )
    .at(-1);
  const checks = Array.isArray(latestPatchReport?.payload.checks)
    ? latestPatchReport.payload.checks
    : [];
  const requiredChecks = [
    "reproduce_unpatched",
    "patched_scenario",
    "patched_after_restart",
  ];
  const allChecksPassed =
    checks.length === requiredChecks.length &&
    checks.every(
      (check, index) =>
        isRecord(check) &&
        check.name === requiredChecks[index] &&
        check.result === "pass",
    );
  const patchAlreadyApplied = latestPatch
    ? events.some(
        (event) =>
          event.kind === "message" &&
          event.payload.type === "patch_applied" &&
          String(event.payload.patch_event_id) === String(latestPatch.id),
      )
    : false;
  const patchHumanApproved = latestPatch
    ? events.some(
        (event) =>
          event.kind === "approval" &&
          event.actor === "human:local" &&
          event.payload.type === "patch_approval" &&
          event.payload.decision === "approved" &&
          String(event.payload.patch_event_id) === String(latestPatch.id),
      )
    : false;
  const verifiedPatchReady =
    latestPatchReport?.payload.verdict === "checks_passed" && allChecksPassed;
  const canApply =
    verifiedPatchReady &&
    ((phase === "AWAIT_APPROVAL" && !patchAlreadyApplied) ||
      (phase === "RESOLVE" && patchAlreadyApplied && patchHumanApproved));
  const hasPatch = latestPatch !== undefined;
  const canReinvestigate =
    ["DIAGNOSE", "REMEDIATE"].includes(phase) &&
    (latestPatchReport?.payload.verdict === "failed" ||
      patchNotPossibleForCurrentDiagnosis) &&
    reinvestigationRounds < 5;
  const canInvestigate =
    hasAlert &&
    (["DETECT", "HYPOTHESIZE", "INVESTIGATE"].includes(phase) ||
      (phase === "DIAGNOSE" && !patchNotPossibleForCurrentDiagnosis) ||
      (phase === "AWAIT_APPROVAL" && hasNewFiringEpisode(events)));
  const canVerify =
    hasPatch &&
    (phase === "VERIFY" ||
      (phase === "REMEDIATE" && latestPatchReport?.payload.verdict !== "failed"));

  return (
    <main className="app-shell">
      <AppHeader active="incident" />

      <section className="incident-heading">
        <div>
          <span className="eyebrow">ON-CALL / ACTIVE INCIDENT</span>
          <h1>Current incident</h1>
          <code className="incident-id">{incidentId}</code>
        </div>
        <div className={`incident-phase phase-state-${phase.toLowerCase()}`}>
          <span className="eyebrow">CURRENT PHASE</span>
          <strong>{phase.replaceAll("_", " ")}</strong>
          <span>{events.length} recorded events</span>
        </div>
      </section>

      <section className="incident-toolbar" aria-label="Choose an incident">
        <form action="/" method="get" className="incident-form">
          <label htmlFor="incident_id">Incident ID</label>
          <div className="input-row">
            <input
              id="incident_id"
              name="incident_id"
              defaultValue={incidentId}
              placeholder={DEFAULT_INCIDENT_ID}
              autoComplete="off"
              required
            />
            <input type="hidden" name="view" value={activeView} />
            <button type="submit">Load incident <span aria-hidden="true">→</span></button>
          </div>
        </form>
        <div className="incident-summary">
          <span className="eyebrow">EVENT LOG</span>
          <span>{events.length} {events.length === 1 ? "event" : "events"}</span>
        </div>
      </section>

      <IncidentProgress phase={phase} transitions={transitions} />

      <IncidentTabs incidentId={incidentId} active={activeView} />

      {result.status === "unavailable" && (
        <div className="state-panel state-error" role="status">
          <span className="state-symbol" aria-hidden="true">!</span>
          <div>
            <h3>Backend unavailable</h3>
            <p>{result.message}</p>
          </div>
        </div>
      )}
      {result.status === "empty" && (
        <div className="state-panel state-empty" role="status">
          <span className="state-symbol" aria-hidden="true">·</span>
          <div>
            <h3>No events yet</h3>
            <p>No events were found for this incident ID. Check the ID or wait for an alert to create an event.</p>
          </div>
        </div>
      )}
      {result.status === "loaded" && activeView === "summary" && (
        <div className="incident-summary-layout">
          <div className="incident-summary-main">
            <AlertSummaryCard events={events} />
            <IncidentHandoffCard events={events} />
            <div className="incident-cards-grid">
              <DiagnosisCard events={events} />
              <ObservationCards events={events} />
            </div>
            <HypothesisCards events={events} />
            <IncidentActions
              incidentId={incidentId}
              phase={phase}
              canInvestigate={canInvestigate}
              canReinvestigate={canReinvestigate}
              canVerify={canVerify}
              canApply={canApply}
              canRedeploy={redeploy.eligible}
              redeployNotice={redeploy.notice}
              initialActiveAction={getActiveAction(events)}
              initialLatestEventId={events.at(-1)?.id ?? 0}
            />
          </div>
          <ActivityTimeline events={events} />
        </div>
      )}
      {result.status === "loaded" && activeView === "patch" && (
        <div className="patch-page">
          <PatchReview
            patch={latestPatch}
            report={latestPatchReport}
            handoff={handoffReport}
            readyForApproval={canApply}
            humanApproved={patchHumanApproved}
            patchApplied={patchAlreadyApplied}
          />
          <ActivityTimeline events={events} />
          <div className="patch-actions">
            <IncidentActions
              incidentId={incidentId}
              phase={phase}
              canInvestigate={canInvestigate}
              canReinvestigate={canReinvestigate}
              canVerify={canVerify}
              canApply={canApply}
              canRedeploy={redeploy.eligible}
              redeployNotice={redeploy.notice}
              initialActiveAction={getActiveAction(events)}
              initialLatestEventId={events.at(-1)?.id ?? 0}
              showPanel={false}
            />
          </div>
        </div>
      )}

      <footer className="page-footer">
        <span>Evidence over assumptions.</span>
        <span>Human sign-off remains required for recovery.</span>
      </footer>
    </main>
  );
}

export default function CurrentIncident({
  searchParams,
}: {
  searchParams: Promise<{
    incident_id?: string | string[];
    view?: string | string[];
  }>;
}) {
  return (
    <Suspense
      fallback={
        <main className="app-shell">
          <AppHeader active="incident" />
          <div className="state-panel state-empty" role="status">
            <div>
              <h3>Loading current incident</h3>
              <p>Reading progress and evidence from the event log…</p>
            </div>
          </div>
        </main>
      }
    >
      <IncidentWorkspace searchParams={searchParams} />
    </Suspense>
  );
}
