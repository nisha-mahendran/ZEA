from datetime import datetime, timezone

from psycopg import Connection

CYCLE_EVENT_TYPE = "investigation_cycle_started"
MAX_REINVESTIGATIONS = 5
VERIFICATION_CHECKS = {
    "reproduce_unpatched",
    "patched_scenario",
    "patched_after_restart",
}
VERIFICATION_RESULTS = {"pass", "fail", "error"}
VERIFICATION_VERDICTS = {"checks_passed", "failed", "unverified"}


def latest_cycle(conn: Connection, incident_id: str) -> dict | None:
    return conn.execute(
        """
        SELECT id, payload
        FROM events
        WHERE incident_id = %s
          AND kind = 'message'
          AND payload->>'type' = %s
        ORDER BY id DESC
        LIMIT 1
        """,
        (incident_id, CYCLE_EVENT_TYPE),
    ).fetchone()


def cycle_bounds(conn: Connection, incident_id: str) -> tuple[int, int] | None:
    cycle = latest_cycle(conn, incident_id)
    if cycle is None:
        return None
    alert_event_id = cycle["payload"].get("alert_event_id")
    if isinstance(alert_event_id, bool) or not isinstance(alert_event_id, int):
        alert_event_id = cycle["id"]
    return cycle["id"], alert_event_id


def latest_reinvestigation(conn: Connection, incident_id: str) -> dict | None:
    bounds = cycle_bounds(conn, incident_id)
    cycle_filter = "AND id > %s" if bounds is not None else ""
    params = (incident_id, bounds[0]) if bounds is not None else (incident_id,)
    return conn.execute(
        f"""
        SELECT id, payload
        FROM events
        WHERE incident_id = %s
          AND kind = 'message'
          AND payload->>'type' = 'reinvestigation_started'
          {cycle_filter}
        ORDER BY id DESC
        LIMIT 1
        """,
        params,
    ).fetchone()


def reinvestigation_rounds(conn: Connection, incident_id: str) -> int:
    bounds = cycle_bounds(conn, incident_id)
    cycle_filter = "AND id > %s" if bounds is not None else ""
    params = (incident_id, bounds[0]) if bounds is not None else (incident_id,)
    row = conn.execute(
        f"""
        SELECT count(*) AS total
        FROM events
        WHERE incident_id = %s
          AND kind = 'message'
          AND payload->>'type' = 'reinvestigation_started'
          {cycle_filter}
        """,
        params,
    ).fetchone()
    return row["total"]


def verification_summaries(conn: Connection, incident_id: str) -> list[dict]:
    bounds = cycle_bounds(conn, incident_id)
    cycle_filter = "AND id > %s" if bounds is not None else ""
    params = (incident_id, bounds[0]) if bounds is not None else (incident_id,)
    rows = conn.execute(
        f"""
        SELECT id, payload
        FROM events
        WHERE incident_id = %s
          AND kind = 'verification'
          AND payload->>'type' = 'report'
          {cycle_filter}
        ORDER BY id DESC
        LIMIT 5
        """,
        params,
    ).fetchall()
    summaries = []
    for row in reversed(rows):
        payload = row["payload"]
        verdict = payload.get("verdict")
        if verdict not in VERIFICATION_VERDICTS:
            continue
        checks = [
            {"name": check["name"], "result": check["result"]}
            for check in payload.get("checks", [])
            if isinstance(check, dict)
            and check.get("name") in VERIFICATION_CHECKS
            and check.get("result") in VERIFICATION_RESULTS
        ]
        summaries.append(
            {
                "event_id": row["id"],
                "kind": "verification",
                "payload": {
                    "type": "verification_summary",
                    "verdict": verdict,
                    "checks": checks,
                },
            }
        )
    return summaries


def remediation_summaries(conn: Connection, incident_id: str) -> list[dict]:
    bounds = cycle_bounds(conn, incident_id)
    cycle_filter = "AND id > %s" if bounds is not None else ""
    params = (incident_id, bounds[0]) if bounds is not None else (incident_id,)
    rows = conn.execute(
        f"""
        SELECT id
        FROM events
        WHERE incident_id = %s
          AND kind = 'message'
          AND payload->>'type' = 'patch_not_possible'
          {cycle_filter}
        ORDER BY id DESC
        LIMIT 5
        """,
        params,
    ).fetchall()
    return [
        {
            "event_id": row["id"],
            "kind": "message",
            "payload": {
                "type": "remediation_summary",
                "outcome": "patch_not_possible",
            },
        }
        for row in reversed(rows)
    ]


def latest_alert_event(conn: Connection, incident_id: str) -> dict | None:
    return conn.execute(
        """
        SELECT id, ts, payload
        FROM events
        WHERE incident_id = %s AND kind = 'alert'
        ORDER BY id DESC
        LIMIT 1
        """,
        (incident_id,),
    ).fetchone()


def new_firing_episode(conn: Connection, incident_id: str) -> dict | None:
    latest = latest_alert_event(conn, incident_id)
    if not latest or latest["payload"].get("status") not in ("firing", "resolved"):
        return None

    starts_at_value = latest["payload"].get("startsAt")
    starts_at = _timestamp(starts_at_value)
    if starts_at is None:
        return None

    episode = conn.execute(
        """
        SELECT id, ts, payload
        FROM events
        WHERE incident_id = %s
          AND kind = 'alert'
          AND payload->>'status' = 'firing'
          AND payload->>'startsAt' = %s
        ORDER BY id
        LIMIT 1
        """,
        (incident_id, starts_at_value),
    ).fetchone()
    if episode is None:
        return None

    cycle = latest_cycle(conn, incident_id)
    if cycle:
        previous_starts_at = _timestamp(cycle["payload"].get("startsAt"))
        if previous_starts_at is None or starts_at <= previous_starts_at:
            return None
        return episode

    completed = conn.execute(
        """
        SELECT ts
        FROM events
        WHERE incident_id = %s
          AND kind = 'state_transition'
          AND payload->>'to' = 'AWAIT_APPROVAL'
        ORDER BY id DESC
        LIMIT 1
        """,
        (incident_id,),
    ).fetchone()
    if completed is None or starts_at <= completed["ts"]:
        return None
    return episode


def _timestamp(value) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
