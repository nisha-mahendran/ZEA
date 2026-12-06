export type IncidentSummary = {
  incident_id: string;
  event_count: number;
  alert_count: number;
  last_event_at: string;
  latest_event_kind: string;
  latest_epistemic_status: string;
  phase: string;
};

export type IncidentSummariesResult =
  | { status: "loaded"; incidents: IncidentSummary[] }
  | { status: "unavailable"; message: string };

function isIncidentSummary(value: unknown): value is IncidentSummary {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const record = value as Record<string, unknown>;
  return (
    typeof record.incident_id === "string" &&
    typeof record.event_count === "number" &&
    typeof record.alert_count === "number" &&
    typeof record.last_event_at === "string" &&
    typeof record.latest_event_kind === "string" &&
    typeof record.latest_epistemic_status === "string" &&
    typeof record.phase === "string"
  );
}

export async function loadIncidentSummaries(): Promise<IncidentSummariesResult> {
  const baseUrl = (process.env.ZEA_API_URL || "http://127.0.0.1:8000").replace(
    /\/+$/,
    "",
  );

  try {
    const response = await fetch(`${baseUrl}/incidents`, { cache: "no-store" });
    if (!response.ok) {
      return {
        status: "unavailable",
        message: `The API returned HTTP ${response.status}. Check the backend and try again.`,
      };
    }

    const data: unknown = await response.json();
    if (!Array.isArray(data) || !data.every(isIncidentSummary)) {
      return {
        status: "unavailable",
        message: "The incidents API returned an unexpected response.",
      };
    }

    return { status: "loaded", incidents: data };
  } catch {
    return {
      status: "unavailable",
      message: `Could not reach the ZEA API at ${baseUrl}. Start the backend or check ZEA_API_URL.`,
    };
  }
}

export function formatTimestamp(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "UTC",
  }).format(date);
}

export function humanize(value: string): string {
  return value.replaceAll("_", " ");
}
