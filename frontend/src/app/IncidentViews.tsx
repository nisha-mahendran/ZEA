import Link from "next/link";
import { formatTimestamp } from "@/lib/incidents";

export type IncidentEvent = {
  id: number;
  incident_id: string;
  ts: string;
  actor: string;
  kind: string;
  epistemic_status: string;
  payload: Record<string, unknown>;
  provenance: Record<string, unknown>;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function getString(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function stringItems(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : [];
}

function humanize(value: string): string {
  return value.replaceAll("_", " ");
}

function lastEvent(
  events: IncidentEvent[],
  predicate: (event: IncidentEvent) => boolean,
): IncidentEvent | undefined {
  return [...events].reverse().find(predicate);
}

function RawDetails({ event }: { event: IncidentEvent }) {
  return (
    <details className="raw-details">
      <summary>View raw details</summary>
      <pre>{JSON.stringify({ payload: event.payload, provenance: event.provenance }, null, 2)}</pre>
    </details>
  );
}

function getPercentage(value: string): string {
  return value.match(/\b\d+(?:\.\d+)?\s*%/)?.[0] ?? "";
}

function getPullRequest(report?: IncidentEvent) {
  const resolution = report && isRecord(report.payload.resolution)
    ? report.payload.resolution
    : {};
  const pullRequest = isRecord(resolution.pull_request)
    ? resolution.pull_request
    : {};
  const number = pullRequest.number;
  const url = getString(pullRequest.url);
  if (
    typeof number !== "number" ||
    !Number.isInteger(number) ||
    !url.startsWith("https://github.com/")
  ) {
    return undefined;
  }
  return { number, url };
}

export function PullRequestLink({ report }: { report?: IncidentEvent }) {
  const pullRequest = getPullRequest(report);
  if (!pullRequest) return null;
  return (
    <a
      className="pull-request-link"
      href={pullRequest.url}
      target="_blank"
      rel="noreferrer"
    >
      Open PR #{pullRequest.number} <span aria-hidden="true">↗</span>
    </a>
  );
}

export function IncidentTabs({
  incidentId,
  active,
}: {
  incidentId: string;
  active: "summary" | "patch";
}) {
  return (
    <nav className="incident-tabs" aria-label="Incident views">
      {(["summary", "patch"] as const).map((view) => (
        <Link
          key={view}
          href={{ pathname: "/", query: { incident_id: incidentId, view } }}
          aria-current={active === view ? "page" : undefined}
          className="incident-tab"
        >
          {view === "summary" ? "Summary" : "Patch"}
        </Link>
      ))}
    </nav>
  );
}

export function AlertSummaryCard({ events }: { events: IncidentEvent[] }) {
  const alert = lastEvent(events, (event) => event.kind === "alert");
  if (!alert) {
    return (
      <article className="incident-card alert-card">
        <span className="eyebrow">ALERT / NOT RECORDED</span>
        <h2>No Alertmanager event</h2>
        <p>There is no alert event in this incident&apos;s event log.</p>
      </article>
    );
  }

  const labels = isRecord(alert.payload.labels) ? alert.payload.labels : {};
  const annotations = isRecord(alert.payload.annotations)
    ? alert.payload.annotations
    : {};
  const summary = getString(annotations.summary);
  const description = getString(annotations.description);
  const service =
    getString(labels.service_name) ||
    getString(labels.service) ||
    getString(labels.job);
  const severity = getString(labels.severity) || "unspecified";
  const errorRate = getPercentage(description);
  const threshold = getPercentage(summary);
  const startsAt = getString(alert.payload.startsAt);
  const alertCount = events.filter((event) => event.kind === "alert").length;
  const title = summary || getString(labels.alertname) || "Alert received";

  return (
    <article className="incident-card alert-card">
      <div className="incident-card-heading">
        <div>
          <span className="eyebrow">PROMETHEUS / ALERTMANAGER</span>
          <h2>{title}</h2>
        </div>
        <span className={`severity-tag severity-${severity.toLowerCase()}`}>
          {severity}
        </span>
      </div>
      {description && <p className="alert-description">{description}</p>}
      <dl className="alert-facts">
        {service && (
          <div>
            <dt>Affected service</dt>
            <dd>{service}</dd>
          </div>
        )}
        {errorRate && (
          <div>
            <dt>Error rate</dt>
            <dd className="fact-alert">{errorRate}</dd>
          </div>
        )}
        {threshold && (
          <div>
            <dt>Alert threshold</dt>
            <dd>{threshold}</dd>
          </div>
        )}
        <div>
          <dt>Signal</dt>
          <dd>{humanize(getString(alert.payload.status) || "unknown")}</dd>
        </div>
        <div>
          <dt>Alert updates</dt>
          <dd>{alertCount}</dd>
        </div>
      </dl>
      {startsAt && (
        <time className="alert-time" dateTime={startsAt}>
          Started {startsAt}
        </time>
      )}
      <RawDetails event={alert} />
    </article>
  );
}

export function IncidentHandoffCard({ events }: { events: IncidentEvent[] }) {
  const report = lastEvent(
    events,
    (event) =>
      event.kind === "report" && event.payload.type === "incident_handoff",
  );
  if (!report) return null;

  const rootCause = isRecord(report.payload.root_cause)
    ? report.payload.root_cause
    : {};
  const verification = isRecord(report.payload.verification)
    ? report.payload.verification
    : {};
  const patch = isRecord(report.payload.patch) ? report.payload.patch : {};
  const resolution = isRecord(report.payload.resolution)
    ? report.payload.resolution
    : {};
  const checks = Array.isArray(verification.checks)
    ? verification.checks.filter(isRecord)
    : [];
  const followUp = stringItems(report.payload.follow_up);
  const citations = Array.isArray(rootCause.citations)
    ? rootCause.citations.filter(isRecord)
    : [];

  return (
    <article className="incident-card handoff-card">
      <div className="incident-card-heading">
        <div>
          <span className="eyebrow">REPORT / ON-CALL HANDOFF</span>
          <h2>What happened</h2>
        </div>
        <PullRequestLink report={report} />
      </div>
      <p className="handoff-summary">
        {getString(report.payload.summary) || "No handoff summary was recorded."}
      </p>
      <dl className="handoff-facts">
        <div>
          <dt>Root cause</dt>
          <dd>{getString(rootCause.statement) || "No diagnosis was recorded."}</dd>
        </div>
        <div>
          <dt>Patch</dt>
          <dd>
            {getString(patch.summary) || "Patch summary not recorded"}
            {stringItems(patch.files).length > 0 && (
              <>
                {" · "}
                {stringItems(patch.files).map((file) => (
                  <code key={file}>{file}</code>
                ))}
              </>
            )}
          </dd>
        </div>
        <div>
          <dt>Local checkout</dt>
          <dd>{getString(resolution.checkout_health) || "Health check not recorded"}</dd>
        </div>
        <div>
          <dt>Verification</dt>
          <dd>{getString(verification.verdict) || "Verdict not recorded"}</dd>
        </div>
      </dl>
      {checks.length > 0 && (
        <ul className="handoff-checks">
          {checks.map((check, index) => (
            <li key={`${getString(check.name)}-${index}`}>
              <span>{checkLabel(getString(check.name))}</span>
              <strong>{checkResultLabel(
                getString(check.name),
                getString(check.result),
              )}</strong>
            </li>
          ))}
        </ul>
      )}
      {citations.length > 0 && (
        <div className="handoff-citations">
          <span className="eyebrow">EVIDENCE REFERENCES</span>
          <ul>
            {citations.map((citation, index) => (
              <li key={`${getString(citation.path)}-${index}`}>
                <code>{getString(citation.path)}</code>
                {typeof citation.start_line === "number" &&
                  `:${citation.start_line}`}
                {typeof citation.end_line === "number" &&
                  citation.end_line !== citation.start_line &&
                  `–${citation.end_line}`}
              </li>
            ))}
          </ul>
        </div>
      )}
      {followUp.length > 0 && (
        <div className="handoff-follow-up">
          <span className="eyebrow">FOLLOW-UP</span>
          <ul>{followUp.map((item) => <li key={item}>{item}</li>)}</ul>
        </div>
      )}
    </article>
  );
}

export function DiagnosisCard({ events }: { events: IncidentEvent[] }) {
  const diagnosis = lastEvent(
    events,
    (event) =>
      event.kind === "message" && event.payload.type === "diagnosis",
  );
  if (!diagnosis) {
    return (
      <article className="incident-card diagnosis-card">
        <span className="eyebrow">ROOT CAUSE</span>
        <h2>No diagnosis recorded</h2>
        <p>The event log does not contain a diagnosis yet.</p>
      </article>
    );
  }

  const payload = diagnosis.payload;
  const confidence = getString(payload.confidence).toLowerCase();
  const knownConfidence = ["high", "medium", "low"].includes(confidence);
  const citations = Array.isArray(payload.citations) ? payload.citations : [];

  return (
    <article className="incident-card diagnosis-card">
      <div className="incident-card-heading">
        <div>
          <span className="eyebrow">ROOT CAUSE / INFERRED</span>
          <h2>{getString(payload.root_cause) || "Diagnosis recorded"}</h2>
        </div>
        <span className="confidence-tag">
          {knownConfidence ? `${confidence} confidence` : "confidence not recorded"}
        </span>
      </div>
      {getString(payload.root_cause_service) && (
        <p className="card-subline">
          Affected service: <strong>{getString(payload.root_cause_service)}</strong>
        </p>
      )}
      {stringItems(payload.evidence_for).length > 0 && (
        <div className="evidence-points">
          <span className="eyebrow">SUPPORTING EVIDENCE</span>
          <ul>
            {stringItems(payload.evidence_for).map((item, index) => (
              <li key={`${item}-${index}`}>{item}</li>
            ))}
          </ul>
        </div>
      )}
      {stringItems(payload.evidence_against).length > 0 && (
        <details className="evidence-disclosure">
          <summary>Contradicting evidence ({stringItems(payload.evidence_against).length})</summary>
          <ul>
            {stringItems(payload.evidence_against).map((item, index) => (
              <li key={`${item}-${index}`}>{item}</li>
            ))}
          </ul>
        </details>
      )}
      {citations.length > 0 && (
        <details className="evidence-disclosure">
          <summary>Code references ({citations.length})</summary>
          <ul>
            {citations.map((citation, index) => {
              const reference = isRecord(citation) ? citation : {};
              const path = getString(reference.path) || "Unknown file";
              const range =
                typeof reference.start_line === "number" &&
                typeof reference.end_line === "number"
                  ? `:${reference.start_line}-${reference.end_line}`
                  : "";
              return <li key={`${path}-${index}`}><code>{path}{range}</code></li>;
            })}
          </ul>
        </details>
      )}
      <RawDetails event={diagnosis} />
    </article>
  );
}

export function HypothesisCards({ events }: { events: IncidentEvent[] }) {
  const hypotheses = events.filter((event) => event.kind === "hypothesis").slice(-3);
  if (hypotheses.length === 0) return null;

  return (
    <section className="incident-card hypothesis-card" aria-labelledby="hypotheses-heading">
      <div className="incident-card-heading">
        <div>
          <span className="eyebrow">MODEL OUTPUT / INFERRED</span>
          <h2 id="hypotheses-heading">Hypotheses</h2>
        </div>
        <span className="confidence-tag">{hypotheses.length} recorded</span>
      </div>
      <ol className="hypothesis-list">
        {hypotheses.map((event) => (
          <li key={event.id}>
            <div>
              <strong>{getString(event.payload.suspected_service) || "Service not specified"}</strong>
              <p>{getString(event.payload.statement) || "Hypothesis recorded."}</p>
            </div>
            <details className="evidence-disclosure">
              <summary>Evidence to test</summary>
              <div className="hypothesis-evidence">
                {stringItems(event.payload.would_support).length > 0 && (
                  <div>
                    <span className="eyebrow">WOULD SUPPORT</span>
                    <ul>{stringItems(event.payload.would_support).map((item, index) => <li key={`${item}-${index}`}>{item}</li>)}</ul>
                  </div>
                )}
                {stringItems(event.payload.would_disprove).length > 0 && (
                  <div>
                    <span className="eyebrow">WOULD DISPROVE</span>
                    <ul>{stringItems(event.payload.would_disprove).map((item, index) => <li key={`${item}-${index}`}>{item}</li>)}</ul>
                  </div>
                )}
              </div>
            </details>
            <RawDetails event={event} />
          </li>
        ))}
      </ol>
    </section>
  );
}

export function ObservationCards({ events }: { events: IncidentEvent[] }) {
  const observations = events
    .filter((event) => event.kind === "observation")
    .slice(-5)
    .reverse();
  if (observations.length === 0) {
    return (
      <article className="incident-card evidence-card">
        <span className="eyebrow">GATHER / OBSERVED</span>
        <h2>No observations recorded</h2>
        <p>Prometheus and trace observations have not been added to this event log.</p>
      </article>
    );
  }

  return (
    <section className="incident-card evidence-card" aria-labelledby="observations-heading">
      <div className="incident-card-heading">
        <div>
          <span className="eyebrow">GATHER / OBSERVED</span>
          <h2 id="observations-heading">Collected evidence</h2>
        </div>
        <span className="confidence-tag">{observations.length} recent observations</span>
      </div>
      <ul className="observation-list">
        {observations.map((event) => {
          const resultCount = Array.isArray(event.payload.results)
            ? event.payload.results.length
            : null;
          const service = getString(event.payload.service);
          const source = getString(event.provenance.source) || "source not recorded";
          return (
            <li key={event.id}>
              <span className="observation-mark" aria-hidden="true">●</span>
              <div>
                <strong>{humanize(getString(event.payload.name) || "observation")}</strong>
                <p>
                  {source}
                  {service ? ` · ${service}` : ""}
                  {resultCount !== null ? ` · ${resultCount} results` : ""}
                </p>
                {getString(event.payload.error) && (
                  <p className="observation-error">{getString(event.payload.error)}</p>
                )}
                <RawDetails event={event} />
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function checkLabel(name: string): string {
  if (name === "reproduce_unpatched") return "Reproduce original failure (unpatched)";
  if (name === "patched_scenario") return "Run scenario with patch";
  if (name === "patched_after_restart") return "Run scenario after restart";
  return humanize(name);
}

function checkResultLabel(name: string, result: string): string {
  if (name === "reproduce_unpatched" && result === "pass") return "Failure reproduced";
  if (name === "reproduce_unpatched" && result === "fail") return "Failure not reproduced";
  if (name !== "reproduce_unpatched" && result === "pass") return "Passed";
  if (result === "fail") return "Failed";
  if (result === "error") return "Could not run";
  return humanize(result);
}

export function VerificationCard({
  report,
  humanApproved,
  patchApplied,
}: {
  report?: IncidentEvent;
  humanApproved: boolean;
  patchApplied: boolean;
}) {
  if (!report) {
    return (
      <article className="incident-card verification-card">
        <span className="eyebrow">VERIFY / NO REPORT</span>
        <h2>Verification has not run</h2>
        <p>No verification report is recorded for the current patch.</p>
      </article>
    );
  }

  const verdict = getString(report.payload.verdict) || "unverified";
  const checks = Array.isArray(report.payload.checks)
    ? report.payload.checks.filter(isRecord)
    : [];
  const notCovered = stringItems(report.payload.not_covered);
  const headline =
    verdict === "checks_passed"
      ? patchApplied
        ? "Checks passed · patch applied"
        : humanApproved
          ? "Checks passed · human approval recorded"
          : "Checks passed · approval still required"
      : verdict === "failed"
        ? "Verification failed · patch needs revision"
        : "Unverified · no recovery claim";

  return (
    <article className={`incident-card verification-card verdict-card-${verdict}`}>
      <div className="incident-card-heading">
        <div>
          <span className="eyebrow">VERIFY / RECORDED RESULT</span>
          <h2>{headline}</h2>
        </div>
        <span className={`verdict-tag verdict-tag-${verdict}`}>
          {humanize(verdict)}
        </span>
      </div>
      {getString(report.payload.summary) && (
        <p className="verification-summary">{getString(report.payload.summary)}</p>
      )}
      {checks.length > 0 && (
        <ul className="verification-checks">
          {checks.map((value, index) => {
            const name = getString(value.name) || `check ${index + 1}`;
            const result = getString(value.result) || "unknown";
            return (
              <li className={`verification-check check-${result}`} key={`${name}-${index}`}>
                <span className="check-icon" aria-hidden="true">
                  {result === "pass" ? "✓" : result === "fail" ? "×" : "!"}
                </span>
                <div>
                  <strong>{checkLabel(name)}</strong>
                  <p>{getString(value.detail) || checkResultLabel(name, result)}</p>
                </div>
                <span>{checkResultLabel(name, result)}</span>
                {isRecord(value.evidence) && Object.keys(value.evidence).length > 0 && (
                  <details className="check-evidence">
                    <summary>Evidence</summary>
                    <pre>{JSON.stringify(value.evidence, null, 2)}</pre>
                  </details>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {notCovered.length > 0 && (
        <div className="not-covered-list">
          <span className="eyebrow">NOT COVERED BY THIS RUN</span>
          <ul>{notCovered.map((item) => <li key={item}>{item}</li>)}</ul>
        </div>
      )}
      <RawDetails event={report} />
    </article>
  );
}

function DiffViewer({ diff }: { diff: string }) {
  return (
    <pre className="diff-viewer" aria-label="Proposed code changes">
      <code>
        {diff.split("\n").map((line, index) => {
          const lineType =
            line.startsWith("+++") || line.startsWith("---") || line.startsWith("@@")
              ? "diff-meta"
              : line.startsWith("+")
                ? "diff-added"
                : line.startsWith("-")
                  ? "diff-removed"
                  : "";
          return (
            <span className={lineType} key={`${index}-${line}`}>
              {line || " "}
              {"\n"}
            </span>
          );
        })}
      </code>
    </pre>
  );
}

export function PatchReview({
  patch,
  report,
  handoff,
  readyForApproval,
  humanApproved,
  patchApplied,
}: {
  patch?: IncidentEvent;
  report?: IncidentEvent;
  handoff?: IncidentEvent;
  readyForApproval: boolean;
  humanApproved: boolean;
  patchApplied: boolean;
}) {
  if (!patch) {
    return (
      <section className="patch-review-empty state-panel state-empty" role="status">
        <span className="state-symbol" aria-hidden="true">·</span>
        <div>
          <h2>No patch recorded</h2>
          <p>ZEA has not proposed a code change for this incident.</p>
        </div>
      </section>
    );
  }

  const fileNames = stringItems(patch.payload.files);
  const edits = Array.isArray(patch.payload.edits)
    ? patch.payload.edits.filter(isRecord)
    : [];
  const editPaths = edits.map((edit) => getString(edit.path)).filter(Boolean);
  const files = fileNames.length > 0 ? fileNames : editPaths;
  const diff = getString(patch.payload.diff);
  const risks = stringItems(patch.payload.risk_notes);
  const reviewStatus = patchApplied
    ? "Patch applied"
    : humanApproved
      ? "Human approval recorded"
      : readyForApproval
        ? "Ready for human approval"
        : "Not ready for approval";

  return (
    <div className="patch-review">
      <article className="incident-card patch-card">
        <div className="incident-card-heading patch-heading">
          <div>
            <span className="eyebrow">REMEDIATION / PROPOSED CHANGE</span>
            <h2>{getString(patch.payload.summary) || "Proposed patch"}</h2>
          </div>
          <span className="confidence-tag">{reviewStatus}</span>
        </div>
        <PullRequestLink report={handoff} />
        {files.length > 0 && (
          <div className="patch-files">
            {files.map((file) => (
              <span className="patch-file" key={file}><code>{file}</code></span>
            ))}
          </div>
        )}
        {diff ? (
          <DiffViewer diff={diff} />
        ) : (
          <p className="patch-no-diff">No unified diff was recorded for this patch.</p>
        )}
        {risks.length > 0 && (
          <div className="risk-notes">
            <span className="eyebrow">REVIEW THESE RISKS</span>
            <ul>{risks.map((risk) => <li key={risk}>{risk}</li>)}</ul>
          </div>
        )}
        <RawDetails event={patch} />
      </article>
      <VerificationCard
        report={report}
        humanApproved={humanApproved}
        patchApplied={patchApplied}
      />
    </div>
  );
}

type ActivityItem = {
  event: IncidentEvent;
  alertCount?: number;
};

function activityCopy({ event, alertCount }: ActivityItem): {
  title: string;
  summary: string;
} {
  const payload = event.payload;
  const type = getString(payload.type);

  if (event.kind === "alert") {
    const labels = isRecord(payload.labels) ? payload.labels : {};
    const annotations = isRecord(payload.annotations) ? payload.annotations : {};
    const title =
      getString(annotations.summary) ||
      getString(labels.alertname) ||
      "Alertmanager alert";
    const status = humanize(getString(payload.status) || "unknown");
    const count = alertCount && alertCount > 1 ? ` · ${alertCount} updates grouped` : "";
    return { title: "Alert received", summary: `${title} · ${status}${count}` };
  }

  if (event.kind === "state_transition") {
    const to = getString(payload.to);
    return {
      title: to ? `Phase · ${humanize(to)}` : "Phase changed",
      summary: getString(payload.reason) || "State transition recorded.",
    };
  }

  if (event.kind === "observation") {
    const source = getString(event.provenance.source) || "system";
    const name = humanize(getString(payload.name) || "observation");
    const count = Array.isArray(payload.results) ? ` · ${payload.results.length} results` : "";
    return {
      title: `${humanize(source)} · ${name}`,
      summary:
        getString(payload.error) ||
        [getString(payload.service), count.trim()].filter(Boolean).join(" · ") ||
        "Observed data recorded.",
    };
  }

  if (event.kind === "hypothesis") {
    return {
      title: "Hypothesis proposed",
      summary: getString(payload.statement) || "An inferred cause was recorded.",
    };
  }

  if (event.kind === "tool_call") {
    const name = getString(payload.name);
    const step = typeof payload.step === "number" ? ` · step ${payload.step}` : "";
    const title =
      name === "investigate"
        ? `Investigation${step}`
        : name === "hypothesize"
          ? "Hypothesis generation"
          : name === "remediate"
            ? "Patch generation"
            : `Read-only tool · ${humanize(name || "call")}`;
    return {
      title,
      summary: getString(payload.error) || "Tool activity recorded; prompt and result are hidden.",
    };
  }

  if (event.kind === "verification") {
    if (type === "report") {
      return {
        title: `Verification · ${humanize(getString(payload.verdict) || "unverified")}`,
        summary: getString(payload.summary) || "Verification report recorded.",
      };
    }
    if (type === "check") {
      const name = getString(payload.name);
      const result = getString(payload.result);
      return {
        title: checkLabel(name),
        summary: [checkResultLabel(name, result), getString(payload.detail)]
          .filter(Boolean)
          .join(" · "),
      };
    }
    return { title: "Verification event", summary: "Verification activity recorded." };
  }

  if (event.kind === "report" && type === "incident_handoff") {
    return {
      title: "On-call handoff written",
      summary: getString(payload.summary) || "Incident report recorded.",
    };
  }

  if (event.kind === "approval") {
    return {
      title: "Human approval",
      summary:
        getString(payload.reason) ||
        getString(payload.status) ||
        "Approval event recorded.",
    };
  }

  if (event.kind === "message") {
    const titles: Record<string, string> = {
      diagnosis: "Root cause diagnosed",
      diagnosis_rejected: "Diagnosis rejected",
      insufficient_evidence: "Insufficient evidence",
      patch: "Patch proposed",
      patch_applied: "Patch applied",
      action_started: "ZEA action started",
      action_finished: "ZEA action finished",
      action_failed: "ZEA action failed",
      investigation_cycle_started: "Investigation restarted",
      reinvestigation_started: "Fresh investigation started",
      investigation_stopped: "Investigation stopped",
      remediation_stopped: "Remediation stopped",
      deployment_started: "Local checkout health check started",
      deployment_succeeded: "Local checkout healthy",
      deployment_failed: "Local checkout health check failed",
      pull_request_created: "GitHub pull request opened",
    };
    const title = titles[type] || `ZEA · ${humanize(type || "update")}`;
    const summary =
      (type === "reinvestigation_started" &&
        `Round ${getString(String(payload.round))} of 5; revisiting hypotheses and allowed source files.`) ||
      getString(payload.root_cause) ||
      getString(payload.summary) ||
      getString(payload.reason) ||
      getString(payload.error) ||
      getString(payload.status) ||
      (type === "patch"
        ? "A code change is available in the Patch view."
        : "Recorded in the incident event log.");
    return { title, summary };
  }

  return {
    title: humanize(event.kind) || "Incident event",
    summary: "Recorded in the incident event log.",
  };
}

function ActivityCard({ item }: { item: ActivityItem }) {
  const { event } = item;
  const copy = activityCopy(item);
  return (
    <li className="activity-event">
      <span className="activity-event-marker" aria-hidden="true" />
      <article className="activity-event-card">
        <div className="activity-event-heading">
          <strong>{copy.title}</strong>
          <span className={`epistemic-badge epistemic-${event.epistemic_status}`}>
            <span className="badge-dot" aria-hidden="true" />
            {humanize(event.epistemic_status)}
          </span>
        </div>
        <p>{copy.summary}</p>
        <div className="activity-event-meta">
          <span>{event.actor}</span>
          <time dateTime={event.ts}>{formatTimestamp(event.ts)} UTC</time>
        </div>
        <RawDetails event={event} />
      </article>
    </li>
  );
}

export function ActivityTimeline({ events }: { events: IncidentEvent[] }) {
  const alerts = events.filter((event) => event.kind === "alert");
  const latestAlert = alerts.at(-1);
  const items: ActivityItem[] = [
    ...events
      .filter((event) => event.kind !== "alert")
      .map((event) => ({ event })),
    ...(latestAlert ? [{ event: latestAlert, alertCount: alerts.length }] : []),
  ].sort((left, right) => {
    const timeDifference =
      Date.parse(left.event.ts) - Date.parse(right.event.ts);
    return timeDifference || left.event.id - right.event.id;
  });
  const visibleItems = items.slice(-10);
  const olderItems = items.slice(0, -10);

  return (
    <section className="live-activity" aria-labelledby="live-activity-heading">
      <div className="activity-section-heading">
        <div>
          <span className="eyebrow">EVENTS / CHRONOLOGICAL</span>
          <h2 id="live-activity-heading">Live AI activity</h2>
        </div>
        <span className="activity-total">{items.length} entries</span>
      </div>
      {items.length === 0 ? (
        <div className="activity-empty">
          <p>Waiting for the first incident event.</p>
        </div>
      ) : (
        <>
          {olderItems.length > 0 && (
            <details className="older-activity">
              <summary>Show {olderItems.length} earlier events</summary>
              <ol className="activity-event-list">
                {olderItems.map((item) => (
                  <ActivityCard key={item.event.id} item={item} />
                ))}
              </ol>
            </details>
          )}
          <ol className="activity-event-list">
            {visibleItems.map((item) => (
              <ActivityCard key={item.event.id} item={item} />
            ))}
          </ol>
        </>
      )}
    </section>
  );
}
