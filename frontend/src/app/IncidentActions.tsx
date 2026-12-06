"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";

type ActionName = "investigate" | "reinvestigate" | "verify" | "apply" | "redeploy";
type ActiveAction = { id: string; action: ActionName };

type IncidentEvent = {
  id?: number;
  payload?: Record<string, unknown>;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function actionLabel(action: ActionName): string {
  if (action === "investigate") return "Investigation";
  if (action === "reinvestigate") return "Re-investigation";
  if (action === "verify") return "Verification";
  if (action === "apply") return "Apply verified patch and create pull request";
  return "Checkout redeployment";
}

function buttonLabel(action: ActionName, phase: string): string {
  if (action === "investigate") return "Investigate and propose patch";
  if (action === "reinvestigate") return "Re-investigate from new evidence";
  if (action === "verify") return "Verify patch in sandbox";
  if (action === "apply") {
    return phase === "RESOLVE"
      ? "Retry Resolve and create pull request"
      : "Approve patch and create pull request";
  }
  return "Redeploy previously approved fix";
}

function actionDescription(action: ActionName): string {
  if (action === "investigate") {
    return "Read-only investigation gathers evidence and prepares a proposed fix.";
  }
  if (action === "reinvestigate") {
    return "Generate fresh hypotheses and inspect the allowed code scope before proposing another patch.";
  }
  if (action === "verify") {
    return "Run the same scenario against the unpatched and patched sandbox copies.";
  }
  if (action === "apply") {
    return "After your confirmation, ZEA applies the verified patch to the local checkout, restarts it, and opens a GitHub pull request. It does not deploy to production.";
  }
  return "Rebuild checkout with a previously approved patch after your confirmation.";
}

export default function IncidentActions({
  incidentId,
  phase,
  canInvestigate,
  canReinvestigate,
  canVerify,
  canApply,
  canRedeploy,
  redeployNotice,
  initialActiveAction,
  initialLatestEventId,
  showPanel = true,
}: {
  incidentId: string;
  phase: string;
  canInvestigate: boolean;
  canReinvestigate: boolean;
  canVerify: boolean;
  canApply: boolean;
  canRedeploy: boolean;
  redeployNotice?: string;
  initialActiveAction: ActiveAction | null;
  initialLatestEventId: number;
  showPanel?: boolean;
}) {
  const router = useRouter();
  const [activeAction, setActiveAction] = useState(initialActiveAction);
  const [starting, setStarting] = useState<ActionName | null>(null);
  const latestEventId = useRef(initialLatestEventId);
  const [notice, setNotice] = useState(
    initialActiveAction
      ? `${actionLabel(initialActiveAction.action)} is running. New event-log entries will appear here.`
      : "",
  );
  const [error, setError] = useState("");
  const [refreshError, setRefreshError] = useState("");

  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const response = await fetch(
          `/api/incidents/${encodeURIComponent(incidentId)}/events`,
          { cache: "no-store" },
        );
        if (!response.ok) throw new Error(`Event refresh returned HTTP ${response.status}`);
        const data: unknown = await response.json();
        if (!Array.isArray(data)) {
          throw new Error("The events API returned an unexpected response.");
        }
        const events = data as IncidentEvent[];
        const newestId = events.reduce(
          (newest, event) =>
            typeof event.id === "number" ? Math.max(newest, event.id) : newest,
          latestEventId.current,
        );
        if (newestId > latestEventId.current) {
          latestEventId.current = newestId;
          router.refresh();
        }
        setRefreshError("");

        if (activeAction) {
          let terminal: Record<string, unknown> | undefined;
          for (const event of events) {
            const payload = event.payload;
            if (
              payload?.action_id === activeAction.id &&
              (payload.type === "action_finished" || payload.type === "action_failed")
            ) {
              terminal = payload;
            }
          }

          if (terminal) {
            if (terminal.type === "action_failed") {
              setError(
                typeof terminal.error === "string"
                  ? terminal.error
                  : `${actionLabel(activeAction.action)} failed. See the event history.`,
              );
              setNotice("");
            } else {
              const result =
                typeof terminal.status === "string" ? terminal.status : "completed";
              setNotice(
                `${actionLabel(activeAction.action)} finished: ${result.replaceAll("_", " ")}. See the recorded results below.`,
              );
              setError("");
            }
            setActiveAction(null);
            return;
          } else {
            setError("");
          }
        }
      } catch (reason) {
        setRefreshError(
          reason instanceof Error ? reason.message : "Could not refresh incident events.",
        );
      }

      if (!stopped) timer = setTimeout(poll, activeAction ? 1800 : 5000);
    };

    void poll();
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [activeAction, incidentId, router]);

  async function start(action: ActionName) {
    if (
      action === "apply" &&
      !window.confirm(
        "Apply the verified patch to the local checkout, rebuild/restart it, and create a GitHub pull request? This edits source files and may briefly interrupt checkout. ZEA will not deploy to production.",
      )
    ) {
      return;
    }
    if (
      action === "redeploy" &&
      !window.confirm(
        "Rebuild and restart the local checkout container using the previously approved patch? This does not apply the newer unverified patch and may briefly interrupt checkout.",
      )
    ) {
      return;
    }
    setStarting(action);
    setError("");
    setRefreshError("");
    setNotice("");
    try {
      const response = await fetch(
        `/api/incidents/${encodeURIComponent(incidentId)}/actions/${action}`,
        { method: "POST" },
      );
      const body = await response.text();
      let data: unknown;
      try {
        data = body ? JSON.parse(body) : null;
      } catch {
        data = null;
      }
      if (!response.ok) {
        const detail = isRecord(data) ? data.detail : null;
        throw new Error(
          typeof detail === "string"
            ? detail
            : `${actionLabel(action)} failed (HTTP ${response.status}): ${
                body.trim().slice(0, 300) || "The API returned no details."
              }`,
        );
      }
      if (!isRecord(data) || typeof data.action_id !== "string") {
        throw new Error("The action API returned an unexpected response.");
      }
      setActiveAction({ id: data.action_id, action });
      setNotice(`${actionLabel(action)} started. New event-log entries will appear here.`);
      router.refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not start the action.");
    } finally {
      setStarting(null);
    }
  }

  const busy = activeAction !== null || starting !== null;
  const availableActions: ActionName[] = [];
  if (canApply) availableActions.push("apply");
  if (canReinvestigate) availableActions.push("reinvestigate");
  if (canVerify) availableActions.push("verify");
  if (canInvestigate) availableActions.push("investigate");
  if (canRedeploy) availableActions.push("redeploy");
  const recommendedAction = availableActions[0];
  const otherActions = availableActions.slice(1);
  const statusMessage = error || refreshError || notice;

  if (!showPanel) {
    return statusMessage ? (
      <p
        className={`action-status${error || refreshError ? " action-error" : ""}`}
        role="status"
        aria-live="polite"
      >
        {statusMessage}
      </p>
    ) : null;
  }

  return (
    <section className="action-panel" aria-labelledby="action-heading">
      <div className="action-copy">
        <span className="eyebrow">Recommended next action</span>
        <h2 id="action-heading">
          {activeAction
            ? `${actionLabel(activeAction.action)} in progress`
            : starting
              ? `Starting ${actionLabel(starting).toLowerCase()}`
              : recommendedAction
                ? buttonLabel(recommendedAction, phase)
                : "Waiting for a safe next step"}
        </h2>
        <p>
          {recommendedAction
            ? actionDescription(recommendedAction)
            : "No action is currently permitted. This view checks the event log for new progress while you keep it open."}
        </p>
      </div>
      <div className="action-controls">
        {recommendedAction && (
          <button
            type="button"
            className="action-button action-primary"
            disabled={busy}
            onClick={() => void start(recommendedAction)}
          >
            {starting === recommendedAction
              ? "Starting…"
              : activeAction?.action === recommendedAction
                ? `${actionLabel(recommendedAction)} in progress…`
                : buttonLabel(recommendedAction, phase)}
          </button>
        )}
        {otherActions.length > 0 && (
          <details className="secondary-actions">
            <summary>Other permitted actions ({otherActions.length})</summary>
            <div>
              {otherActions.map((action) => (
                <button
                  key={action}
                  type="button"
                  className="action-button"
                  disabled={busy}
                  onClick={() => void start(action)}
                >
                  {buttonLabel(action, phase)}
                </button>
              ))}
            </div>
          </details>
        )}
      </div>
      {redeployNotice && (
        <p className="action-status action-error" role="status" aria-live="polite">
          {redeployNotice}
        </p>
      )}
      {(notice || error || refreshError) && (
        <p
          className={`action-status${error || refreshError ? " action-error" : ""}`}
          role="status"
          aria-live="polite"
        >
          {error || refreshError || notice}
        </p>
      )}
    </section>
  );
}
