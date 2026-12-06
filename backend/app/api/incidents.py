from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel

from app.db import get_connection

router = APIRouter(prefix="/incidents", tags=["incidents"])


class IncidentSummary(BaseModel):
    incident_id: str
    event_count: int
    alert_count: int
    last_event_at: datetime
    latest_event_kind: str
    latest_epistemic_status: str
    phase: str


@router.get("", response_model=list[IncidentSummary])
def list_incidents():
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT e.incident_id,
                   COUNT(*) AS event_count,
                   COUNT(*) FILTER (WHERE e.kind = 'alert') AS alert_count,
                   MAX(e.ts) AS last_event_at,
                   latest.kind AS latest_event_kind,
                   latest.epistemic_status AS latest_epistemic_status,
                   COALESCE(phase.phase, 'DETECT') AS phase
            FROM events AS e
            JOIN LATERAL (
                SELECT id, ts, kind, epistemic_status
                FROM events
                WHERE incident_id = e.incident_id
                ORDER BY ts DESC, id DESC
                LIMIT 1
            ) AS latest ON TRUE
            LEFT JOIN LATERAL (
                SELECT payload ->> 'to' AS phase
                FROM events
                WHERE incident_id = e.incident_id
                  AND kind = 'state_transition'
                ORDER BY ts DESC, id DESC
                LIMIT 1
            ) AS phase ON TRUE
            GROUP BY e.incident_id, latest.kind,
                     latest.id, latest.ts, latest.epistemic_status, phase.phase
            ORDER BY latest.ts DESC, latest.id DESC
            """
        ).fetchall()
    return rows
