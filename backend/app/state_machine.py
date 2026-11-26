from psycopg import Connection

from app.event_store import insert_event
from app.models.event import EventCreate
from app.states import INITIAL_PHASE, Phase, can_transition


class InvalidTransition(Exception):
    pass


def get_current_phase(conn: Connection, incident_id: str) -> Phase:
    row = conn.execute(
        """
        SELECT payload->>'to' AS phase
        FROM events
        WHERE incident_id = %s AND kind = 'state_transition'
        ORDER BY id DESC
        LIMIT 1
        """,
        (incident_id,),
    ).fetchone()
    if row is None:
        return INITIAL_PHASE
    return Phase(row["phase"])


def transition(
    conn: Connection,
    incident_id: str,
    target: Phase,
    reason: str,
    actor: str = "zea",
) -> dict:
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (incident_id,))
    current = get_current_phase(conn, incident_id)
    if not can_transition(current, target):
        raise InvalidTransition(f"{current.value} -> {target.value} is not allowed")
    return insert_event(
        conn,
        incident_id,
        EventCreate(
            actor=actor,
            kind="state_transition",
            epistemic_status="observed",
            payload={"from": current.value, "to": target.value, "reason": reason},
        ),
    )