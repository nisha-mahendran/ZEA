import math
import re
from datetime import datetime, timezone

from psycopg import Connection

from app.event_store import insert_event
from app.jaeger import JaegerError, error_summary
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

MAX_TRACE_SERVICES = 3
SERVICE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")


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


def _find_service_names(value, found: list[str]) -> None:
    """Collect every "service_name" value, however deeply it is nested."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "service_name" and isinstance(item, str):
                if SERVICE_NAME.fullmatch(item) and item not in found:
                    found.append(item)
            else:
                _find_service_names(item, found)
    elif isinstance(value, list):
        for item in value:
            _find_service_names(item, found)


def _alerting_services(conn: Connection, incident_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT payload FROM events WHERE incident_id = %s AND kind = 'alert' "
        "ORDER BY ts DESC, id DESC",
        (incident_id,),
    ).fetchall()
    found: list[str] = []
    for row in rows:
        _find_service_names(row["payload"], found)
    return found[:MAX_TRACE_SERVICES]


def _observe(conn: Connection, incident_id: str, payload: dict, source: str, queried_at: str):
    return insert_event(
        conn,
        incident_id,
        EventCreate(
            actor="zea",
            kind="observation",
            epistemic_status="observed",
            payload=payload,
            provenance={"source": source, "queried_at": queried_at},
        ),
    )


def gather_context(conn: Connection, incident_id: str) -> list[dict]:
    if get_current_phase(conn, incident_id) == Phase.DETECT:
        transition(
            conn, incident_id, Phase.GROUP,
            reason="grouping not built yet: one alert is one incident",
        )
    transition(
        conn, incident_id, Phase.GATHER,
        reason="collecting metrics and error traces",
    )

    events = []
    for name, promql in QUERIES.items():
        queried_at = datetime.now(timezone.utc).isoformat()
        try:
            payload = {"name": name, "promql": promql, "results": _clean(query(promql))}
        except PrometheusError as exc:
            payload = {"name": name, "promql": promql, "results": [], "error": str(exc)}
        events.append(_observe(conn, incident_id, payload, "prometheus", queried_at))

    for service in _alerting_services(conn, incident_id):
        queried_at = datetime.now(timezone.utc).isoformat()
        payload = {"name": "error_traces", "service": service}
        try:
            payload.update(error_summary(service))
        except JaegerError as exc:
            payload.update({"traces_read": 0, "errors": [], "error": str(exc)})
        events.append(_observe(conn, incident_id, payload, "jaeger", queried_at))

    transition(
        conn, incident_id, Phase.HYPOTHESIZE,
        reason=f"collected {len(events)} observations",
    )
    return events 