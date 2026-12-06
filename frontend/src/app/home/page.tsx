import type { Metadata } from "next";
import Link from "next/link";
import { connection } from "next/server";
import { Suspense } from "react";
import AppHeader from "../AppHeader";
import { formatTimestamp, humanize, loadIncidentSummaries } from "@/lib/incidents";

export const metadata: Metadata = {
  title: "Home · ZEA",
  description: "Current incident activity from ZEA's append-only event log.",
};

async function HomeContent() {
  await connection();
  const result = await loadIncidentSummaries();
  const incidents = result.status === "loaded" ? result.incidents : [];
  const totalEvents = incidents.reduce((total, incident) => total + incident.event_count, 0);
  const totalAlerts = incidents.reduce((total, incident) => total + incident.alert_count, 0);
  const phaseCounts = incidents.reduce<Record<string, number>>((counts, incident) => {
    counts[incident.phase] = (counts[incident.phase] || 0) + 1;
    return counts;
  }, {});

  return (
    <main className="app-shell">
      <AppHeader active="home" />
      <section className="screen-heading">
        <div>
          <span className="eyebrow">ON-CALL / OVERVIEW</span>
          <h1>Shift overview</h1>
          <p>What ZEA has recorded, what it is working through, and where the evidence stands.</p>
        </div>
        <span className="screen-index">01 — CONTROL ROOM</span>
      </section>

      {result.status === "unavailable" ? (
        <div className="state-panel state-error" role="status">
          <span className="state-symbol" aria-hidden="true">!</span>
          <div>
            <h3>Event log unavailable</h3>
            <p>{result.message}</p>
          </div>
        </div>
      ) : (
        <>
          <section className="metric-strip" aria-label="Event log totals">
            <div className="metric">
              <span className="eyebrow">INCIDENT RECORDS</span>
              <strong>{incidents.length}</strong>
              <small>Distinct incident IDs</small>
            </div>
            <div className="metric">
              <span className="eyebrow">EVENTS RECORDED</span>
              <strong>{totalEvents}</strong>
              <small>Append-only entries</small>
            </div>
            <div className="metric metric-alert">
              <span className="eyebrow">ALERT EVENTS</span>
              <strong>{totalAlerts}</strong>
              <small>Alert records in the log</small>
            </div>
          </section>

          <section className="overview-grid">
            <div className="activity-section">
              <div className="section-heading">
                <div>
                  <span className="eyebrow">LATEST CHANGES / UTC</span>
                  <h2>Recent activity</h2>
                </div>
                <Link className="text-link" href="/history">All incidents <span aria-hidden="true">→</span></Link>
              </div>
              {incidents.length === 0 ? (
                <div className="state-panel state-empty" role="status">
                  <span className="state-symbol" aria-hidden="true">·</span>
                  <div>
                    <h3>No incidents recorded</h3>
                    <p>When ZEA records an incident, its latest event will appear here.</p>
                  </div>
                </div>
              ) : (
                <div className="activity-list">
                  {incidents.slice(0, 6).map((incident, index) => (
                    <Link
                      className="activity-row"
                      href={{ pathname: "/", query: { incident_id: incident.incident_id } }}
                      key={incident.incident_id}
                    >
                      <span className="activity-index">{String(index + 1).padStart(2, "0")}</span>
                      <span className="activity-main">
                        <code>{incident.incident_id}</code>
                        <small>{humanize(incident.latest_event_kind)}</small>
                      </span>
                      <span className={`phase-tag phase-${incident.phase.toLowerCase()}`}>
                        {humanize(incident.phase)}
                      </span>
                      <time dateTime={incident.last_event_at}>
                        {formatTimestamp(incident.last_event_at)}
                      </time>
                      <span className="row-arrow" aria-hidden="true">↗</span>
                    </Link>
                  ))}
                </div>
              )}
            </div>

            <aside className="phase-summary-list" aria-labelledby="phase-summary-heading">
              <span className="eyebrow">STATE MACHINE / NOW</span>
              <h2 id="phase-summary-heading">Current phases</h2>
              {Object.keys(phaseCounts).length === 0 ? (
                <p className="quiet-copy">No phase transitions recorded.</p>
              ) : (
                <ul>
                  {Object.entries(phaseCounts)
                    .sort(([left], [right]) => left.localeCompare(right))
                    .map(([phase, count]) => (
                      <li key={phase}>
                        <span className="phase-lamp" aria-hidden="true" />
                        <span>{humanize(phase)}</span>
                        <strong>{count}</strong>
                      </li>
                    ))}
                </ul>
              )}
              <p className="phase-summary-note">
                Derived from each incident&apos;s latest transition; incidents without one remain in DETECT.
              </p>
            </aside>
          </section>
        </>
      )}

      <footer className="page-footer">
        <span>READ-ONLY VIEW / EVENT LOG IS THE SOURCE OF TRUTH</span>
        <span>Human sign-off remains required for recovery.</span>
      </footer>
    </main>
  );
}

export default function HomePage() {
  return (
    <Suspense
      fallback={
        <main className="app-shell">
          <AppHeader active="home" />
          <div className="state-panel state-empty" role="status">
            <div>
              <h3>Loading shift overview</h3>
              <p>Reading incident summaries from the event log…</p>
            </div>
          </div>
        </main>
      }
    >
      <HomeContent />
    </Suspense>
  );
}
