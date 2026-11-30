"""Run verification for one incident, by hand.

Usage (from C:\\ZEA\\backend):
    python -m scripts.run_verification INCIDENT_ID          # check only
    python -m scripts.run_verification INCIDENT_ID --run    # really verify
"""

import argparse
import sys

from app.db import get_connection
from app.state_machine import get_current_phase
from app.states import Phase
from app.verify import verify

READY_PHASES = (Phase.REMEDIATE, Phase.VERIFY)


def find_patch(conn, incident_id):
    """Return the latest patch event for this incident, or None."""
    return conn.execute(
        """
        SELECT id, payload FROM events
        WHERE incident_id = %s AND kind = 'message' AND payload->>'type' = 'patch'
        ORDER BY ts DESC, id DESC
        LIMIT 1
        """,
        (incident_id,),
    ).fetchone()


def verification_events(conn, incident_id):
    """Return all verification events for this incident, oldest first."""
    return conn.execute(
        """
        SELECT id, payload FROM events
        WHERE incident_id = %s AND kind = 'verification'
        ORDER BY ts, id
        """,
        (incident_id,),
    ).fetchall()


def preflight(conn, incident_id):
    """Print what was found and return a list of reasons we cannot run."""
    problems = []

    phase = get_current_phase(conn, incident_id)
    print(f"Incident: {incident_id}")
    print(f"Phase:    {phase.value}")
    if phase not in READY_PHASES:
        problems.append("phase must be REMEDIATE or VERIFY")

    patch = find_patch(conn, incident_id)
    if patch is None:
        problems.append("no patch event found")
    elif not patch["payload"].get("diff"):
        problems.append("the latest patch has no diff")
    else:
        print(f"Patch event: {patch['id']}")
        print("\n--- diff that will be tested ---")
        print(patch["payload"]["diff"])
        print("--- end of diff ---")

    return problems


def print_new_events(events):
    for event in events:
        payload = event["payload"]
        kind = payload.get("type")
        if kind == "check":
            print(f"[{payload.get('result')}] {payload.get('name')}: {payload.get('detail')}")
        elif kind == "report":
            print(f"\nReport: {payload.get('summary')}")
            print("Not covered:")
            for item in payload.get("not_covered", []):
                print(f"  - {item}")
        else:
            print(f"{kind}: {payload}")


def main():
    parser = argparse.ArgumentParser(description="Verify the latest patch of an incident.")
    parser.add_argument("incident_id")
    parser.add_argument("--run", action="store_true", help="really run the verification")
    parser.add_argument("--product-id", default="0PUK6V6EV0")
    parser.add_argument("--required-text", default=None)
    args = parser.parse_args()

    with get_connection() as conn:
        problems = preflight(conn, args.incident_id)
        seen = {event["id"] for event in verification_events(conn, args.incident_id)}

    if problems:
        print("\nNot ready:")
        for problem in problems:
            print(f"  - {problem}")
        return 1

    if not args.run:
        print("\nReady. Nothing was run. Add --run to verify.")
        return 0

    print("\nRunning verification. Building images can take several minutes...")
    with get_connection() as conn:
        outcome = verify(
            conn,
            args.incident_id,
            product_id=args.product_id,
            required_text=args.required_text,
        )

    # Read back from the database, so we show what was actually recorded.
    with get_connection() as conn:
        events = verification_events(conn, args.incident_id)
        phase = get_current_phase(conn, args.incident_id)

    print()
    print_new_events([event for event in events if event["id"] not in seen])
    print(f"\nVerdict: {outcome.verdict}")
    print(f"Phase:   {phase.value}")
    if outcome.error:
        print(f"Error:   {outcome.error}")

    return 0 if outcome.verdict == "checks_passed" else 1


if __name__ == "__main__":
    sys.exit(main())