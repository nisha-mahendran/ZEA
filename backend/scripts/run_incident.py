"""Run ZEA's pipeline for one real incident, by hand.

Usage (from C:\\ZEA\\backend):
    python -m scripts.run_incident                       # list recent incidents
    python -m scripts.run_incident INCIDENT_ID           # check only
    python -m scripts.run_incident INCIDENT_ID --run     # investigate and patch

It continues from the incident's current phase, so after a model error you can
run the same command again. It stops once there is a patch; verify that with
scripts.run_verification.
"""

import argparse
import json
import sys

from app.db import get_connection
from app.gather import gather_context
from app.hypothesize import generate_hypotheses
from app.investigate import investigate
from app.remediate import remediate
from app.state_machine import get_current_phase
from app.states import Phase

# Which step to run in each phase.
STEPS = {
    Phase.DETECT: ("gather context", gather_context),
    Phase.HYPOTHESIZE: ("form hypotheses", generate_hypotheses),
    Phase.INVESTIGATE: ("investigate the code", investigate),
    Phase.DIAGNOSE: ("write a patch", remediate),
}

SHOWN_KINDS = ("observation", "hypothesis", "message", "tool_call")


def list_incidents(conn):
    return conn.execute(
        """
        SELECT incident_id, max(ts) AS last_alert
        FROM events
        WHERE kind = 'alert'
        GROUP BY incident_id
        ORDER BY last_alert DESC
        LIMIT 10
        """
    ).fetchall()


def incident_events(conn, incident_id):
    return conn.execute(
        "SELECT id, kind, payload FROM events WHERE incident_id = %s ORDER BY ts, id",
        (incident_id,),
    ).fetchall()


def short(value, limit=600):
    text = json.dumps(value, default=str)
    return text if len(text) <= limit else text[:limit] + " ...(cut)"


def print_event(event):
    kind, payload = event["kind"], event["payload"]
    if kind not in SHOWN_KINDS:
        return
    if kind == "tool_call":
        # Model prompts are long. Show only the name and any error.
        line = f"  tool_call: {payload.get('name')}"
        if payload.get("error"):
            line += f"  ERROR: {short(payload['error'], 300)}"
        print(line)
    elif payload.get("type") == "patch":
        print(f"  patch: {payload.get('summary')}\n")
        print(payload.get("diff"))
    else:
        print(f"  {kind}: {short(payload)}")


def run_pipeline(incident_id):
    while True:
        # A fresh transaction per step, so finished steps stay saved.
        with get_connection() as conn:
            phase = get_current_phase(conn, incident_id)
            if phase not in STEPS:
                break
            seen = {event["id"] for event in incident_events(conn, incident_id)}

        label, step = STEPS[phase]
        print(f"\n== {phase.value}: {label} ==", flush=True)
        with get_connection() as conn:
            outcome = step(conn, incident_id)

        with get_connection() as conn:
            for event in incident_events(conn, incident_id):
                if event["id"] not in seen:
                    print_event(event)
            new_phase = get_current_phase(conn, incident_id)

        if new_phase == phase:
            print(f"\nStopped: still in {phase.value}.")
            for name in ("error", "insufficient_reason", "cannot_patch_reason"):
                reason = getattr(outcome, name, None)
                if reason:
                    print(f"  {name}: {reason}")
            return 1

    print(f"\nPhase is now {phase.value}.")
    if phase == Phase.REMEDIATE:
        print("A patch is ready. Check it with:")
        print(f"  python -m scripts.run_verification {incident_id}")
        return 0
    print("This script has no step for that phase.")
    return 1


def main():
    parser = argparse.ArgumentParser(description="Investigate one incident.")
    parser.add_argument("incident_id", nargs="?")
    parser.add_argument("--run", action="store_true", help="really run the pipeline")
    args = parser.parse_args()

    with get_connection() as conn:
        if args.incident_id is None:
            rows = list_incidents(conn)
            if not rows:
                print("No incidents with alerts yet.")
            for row in rows:
                phase = get_current_phase(conn, row["incident_id"])
                print(f"{row['incident_id']}  {phase.value}  last alert {row['last_alert']}")
            return 0

        events = incident_events(conn, args.incident_id)
        if not any(event["kind"] == "alert" for event in events):
            print("No alert found for that incident ID. Nothing was run.")
            return 1
        phase = get_current_phase(conn, args.incident_id)

    print(f"Incident: {args.incident_id}\nPhase:    {phase.value}")
    if not args.run:
        print("Nothing was run. Add --run to write to the real database.")
        return 0
    return run_pipeline(args.incident_id)


if __name__ == "__main__":
    sys.exit(main()) 