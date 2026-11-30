"""Run the real verification with a hand-made patch, in the TEST database.

Usage (from C:\\ZEA\\backend):
    python -m scripts.dry_run_verification PATH_TO_DIFF
"""

import sys
import time
from pathlib import Path

from app.config import settings
from app.db import get_connection
from app.event_store import insert_event
from app.models.event import EventCreate
from app.state_machine import get_current_phase, transition
from app.states import Phase
from app.verify import verify
from scripts.run_verification import print_new_events, verification_events

PATH_TO_REMEDIATE = (
    Phase.GROUP,
    Phase.GATHER,
    Phase.HYPOTHESIZE,
    Phase.INVESTIGATE,
    Phase.DIAGNOSE,
    Phase.REMEDIATE,
)


def main():
    if len(sys.argv) != 2:
        print("Give the path of one diff file.")
        return 1

    # read_bytes keeps line endings exactly as they are in the file.
    diff = Path(sys.argv[1]).read_bytes().decode("utf-8")
    if not diff.strip():
        print("The diff file is empty.")
        return 1

    test_db = settings.postgres_test_db
    if test_db == settings.postgres_db:
        print("Test database and real database have the same name. Stopping.")
        return 1

    incident_id = f"dry-run-{int(time.time())}"
    print(f"Database: {test_db}\nIncident: {incident_id}")

    # Set up a fake incident that already has a patch.
    with get_connection(test_db) as conn:
        for phase in PATH_TO_REMEDIATE:
            transition(conn, incident_id, phase, "dry run setup")
        insert_event(
            conn,
            incident_id,
            EventCreate(
                actor="system",
                kind="message",
                epistemic_status="inferred",
                payload={"type": "patch", "summary": "hand-made dry run patch", "diff": diff},
                provenance={"source": "manual dry run"},
            ),
        )

    print("Running verification. Building images can take several minutes...")
    with get_connection(test_db) as conn:
        outcome = verify(conn, incident_id)

    with get_connection(test_db) as conn:
        print()
        print_new_events(verification_events(conn, incident_id))
        print(f"\nVerdict: {outcome.verdict}")
        print(f"Phase:   {get_current_phase(conn, incident_id).value}")
        if outcome.error:
            print(f"Error:   {outcome.error}")

    return 0 if outcome.verdict == "checks_passed" else 1


if __name__ == "__main__":
    sys.exit(main())