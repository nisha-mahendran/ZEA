import math
from datetime import datetime, timezone

from psycopg import Connection

from app.event_store import insert_event
from app.models.event import EventCreate
from app.prometheus import PrometheusError, query
from app.state_machine import get_current_phase, transition
from app.states import Phase

SERVER_CALLS = 'traces_span_metrics_calls_total{span_kind="SPAN_KIND_SERVER"}'
ERROR_CALLS = (
    'traces_span_metrics_calls_total{span_kind="SPAN_KIND_SERVER", '
    'status_code="STATUS_CODE_ERROR"}'
)

QUERIES = {
    "request_rate_now": f"sum by (service_name) (rate({SERVER_CALLS}[3m]))",
    "request_rate_15m_ago": f"sum by (service_name) (rate({SERVER_CALLS}[3m] offset 15m))",
    "error_ratio_now": (
        f"sum by (service_name) (rate({ERROR_CALLS}[3m])) "
        f"/ sum by (service_name) (rate({SERVER_CALLS}[3m]))"
    ),
}


def _clean(results: list[dict]) -> list[dict]:
    rows = []
    for item in results:
        try:
            value = float(item["value"][1])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        service = item.get("metric", {}).get("service_name", "unknown")
        rows.append({"service": service, "value": value})
    return sorted(rows, key=lambda row: row["service"])


def gather_context(conn: Connection, incident_id: str) -> list[dict]:
    if get_current_phase(conn, incident_id) == Phase.DETECT:
        transition(
            conn, incident_id, Phase.GROUP,
            reason="grouping not built yet: one alert is one incident",
        )
    transition(conn, incident_id, Phase.GATHER, reason="collecting metrics from Prometheus")

    events = []
    for name, promql in QUERIES.items():
        queried_at = datetime.now(timezone.utc).isoformat()
        try:
            payload = {"name": name, "promql": promql, "results": _clean(query(promql))}
        except PrometheusError as exc:
            payload = {"name": name, "promql": promql, "results": [], "error": str(exc)}
        events.append(
            insert_event(
                conn,
                incident_id,
                EventCreate(
                    actor="zea",
                    kind="observation",
                    epistemic_status="observed",
                    payload=payload,
                    provenance={"source": "prometheus", "queried_at": queried_at},
                ),
            )
        )

    transition(
        conn, incident_id, Phase.HYPOTHESIZE,
        reason=f"collected {len(events)} observations",
    )
    return events