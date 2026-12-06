import type { Metadata } from "next";
import { connection } from "next/server";
import { Suspense } from "react";
import AppHeader from "../AppHeader";
import IncidentRegister from "../IncidentRegister";
import { loadIncidentSummaries } from "@/lib/incidents";

export const metadata: Metadata = {
  title: "Incident history · ZEA",
  description: "Search and review incidents recorded by ZEA.",
};

async function HistoryContent() {
  await connection();
  const result = await loadIncidentSummaries();

  return (
    <main className="app-shell">
      <AppHeader active="history" />
      <section className="screen-heading">
        <div>
          <span className="eyebrow">EVENT RECORD / INDEX</span>
          <h1>Incident history</h1>
          <p>Every row links back to the original event sequence. Nothing here is edited or inferred.</p>
        </div>
        <span className="screen-index">03 — ARCHIVE</span>
      </section>

      {result.status === "unavailable" ? (
        <div className="state-panel state-error" role="status">
          <span className="state-symbol" aria-hidden="true">!</span>
          <div>
            <h3>Event log unavailable</h3>
            <p>{result.message}</p>
          </div>
        </div>
      ) : result.incidents.length === 0 ? (
        <div className="state-panel state-empty" role="status">
          <span className="state-symbol" aria-hidden="true">·</span>
          <div>
            <h3>No incidents recorded</h3>
            <p>New incidents will be indexed here as their events are recorded.</p>
          </div>
        </div>
      ) : (
        <IncidentRegister incidents={result.incidents} />
      )}

      <footer className="page-footer">
        <span>ORDERED BY MOST RECENT EVENT</span>
        <span>All counts are derived from the event log.</span>
      </footer>
    </main>
  );
}

export default function HistoryPage() {
  return (
    <Suspense
      fallback={
        <main className="app-shell">
          <AppHeader active="history" />
          <div className="state-panel state-empty" role="status">
            <div>
              <h3>Loading incident history</h3>
              <p>Reading incident summaries from the event log…</p>
            </div>
          </div>
        </main>
      }
    >
      <HistoryContent />
    </Suspense>
  );
}
