"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import {
  formatTimestamp,
  humanize,
  type IncidentSummary,
} from "@/lib/incidents";

export default function IncidentRegister({
  incidents,
}: {
  incidents: IncidentSummary[];
}) {
  const [query, setQuery] = useState("");
  const [phase, setPhase] = useState("all");
  const phases = useMemo(
    () => [...new Set(incidents.map((incident) => incident.phase))].sort(),
    [incidents],
  );
  const filtered = incidents.filter((incident) => {
    const matchesQuery = incident.incident_id
      .toLowerCase()
      .includes(query.trim().toLowerCase());
    return matchesQuery && (phase === "all" || incident.phase === phase);
  });

  return (
    <>
      <form className="history-filters" role="search" onSubmit={(event) => event.preventDefault()}>
        <label className="filter-field">
          <span>Find incident</span>
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search incident ID"
          />
        </label>
        <label className="filter-field filter-phase">
          <span>Current phase</span>
          <select value={phase} onChange={(event) => setPhase(event.target.value)}>
            <option value="all">All phases</option>
            {phases.map((value) => (
              <option value={value} key={value}>{humanize(value)}</option>
            ))}
          </select>
        </label>
        <span className="filter-count">
          {filtered.length} {filtered.length === 1 ? "RECORD" : "RECORDS"}
        </span>
      </form>

      {filtered.length === 0 ? (
        <div className="state-panel state-empty" role="status">
          <span className="state-symbol" aria-hidden="true">·</span>
          <div>
            <h3>No matching incidents</h3>
            <p>Try a different incident ID or phase.</p>
          </div>
        </div>
      ) : (
        <div className="incident-register" aria-label="Incident history">
          <div className="register-head" aria-hidden="true">
            <span>INCIDENT / LAST EVENT</span>
            <span>PHASE</span>
            <span>EVENTS</span>
            <span>LAST UPDATED (UTC)</span>
          </div>
          {filtered.map((incident, index) => (
            <Link
              className="register-row"
              href={{ pathname: "/", query: { incident_id: incident.incident_id } }}
              key={incident.incident_id}
            >
              <span className="register-incident">
                <span className="register-index">{String(index + 1).padStart(2, "0")}</span>
                <span>
                  <code>{incident.incident_id}</code>
                  <small>{humanize(incident.latest_event_kind)}</small>
                </span>
              </span>
              <span className={`phase-tag phase-${incident.phase.toLowerCase()}`}>
                {humanize(incident.phase)}
              </span>
              <span className="register-count">
                {incident.event_count} <small>events</small>
              </span>
              <time dateTime={incident.last_event_at}>
                {formatTimestamp(incident.last_event_at)}
              </time>
            </Link>
          ))}
        </div>
      )}
    </>
  );
}
