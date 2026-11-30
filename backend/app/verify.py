from dataclasses import dataclass

from psycopg import Connection

from app.event_store import insert_event
from app.models.event import EventCreate
from app.models.verification import CheckResult, build_report
from app.probes import run_check
from app.sandbox import Sandbox, SandboxError, describe_source
from app.state_machine import InvalidTransition, get_current_phase, transition
from app.states import Phase

# The first product in the load generator's list. The fault is keyed by product,
# so any product should reproduce it, but only this one has been chosen.
PRODUCT_ID = "0PUK6V6EV0"
DETAIL_LIMIT = 500

RED = "reproduce_unpatched"
GREEN = "patched_scenario"
RESTART = "patched_after_restart"

REPORT_STATUS = {
    "checks_passed": "verified",
    "failed": "rejected",
    "unverified": "inferred",
}


@dataclass
class VerifyOutcome:
    report: dict | None = None
    verdict: str | None = None
    error: str | None = None


def _latest_patch(conn: Connection, incident_id: str) -> dict | None:
    return conn.execute(
        """
        SELECT id, payload
        FROM events
        WHERE incident_id = %s AND kind = 'message' AND payload->>'type' = 'patch'
        ORDER BY id DESC
        LIMIT 1
        """,
        (incident_id,),
    ).fetchone()


def _record(
    conn: Connection, incident_id: str, payload: dict, status: str, provenance: dict
) -> dict:
    event = insert_event(
        conn,
        incident_id,
        EventCreate(
            actor="zea",
            kind="verification",
            epistemic_status=status,
            payload=payload,
            provenance=provenance,
        ),
    )
    # A run takes minutes. Commit each step so a crash keeps what was learned
    # and the timeline can show it as it happens.
    conn.commit()
    return event


def _sandbox_error(name: str, exc: Exception) -> CheckResult:
    text = str(exc).replace("\x00", "")
    return CheckResult(
        name=name, result="error", detail=f"Sandbox problem: {text}"[:DETAIL_LIMIT]
    )


def _step(name: str, action) -> CheckResult:
    try:
        return action()
    except SandboxError as exc:
        return _sandbox_error(name, exc)


def _shop_info(box) -> dict:
    try:
        return describe_source(box.root)
    except SandboxError as exc:
        return {"commit": None, "uncommitted_changes": None, "error": str(exc)[:200]}


def _stop(conn: Connection, incident_id: str, reason: str) -> VerifyOutcome:
    _record(
        conn, incident_id, {"type": "stopped", "reason": reason},
        "observed", {"source": "verify"},
    )
    return VerifyOutcome(error=reason)


def verify(
    conn: Connection,
    incident_id: str,
    sandbox_factory=Sandbox,
    probe=run_check,
    product_id: str = PRODUCT_ID,
    required_text: str | None = None,
) -> VerifyOutcome:
    phase = get_current_phase(conn, incident_id)
    if phase not in (Phase.REMEDIATE, Phase.VERIFY):
        raise InvalidTransition(f"cannot verify in phase {phase.value}")

    patch_event = _latest_patch(conn, incident_id)
    if patch_event is None:
        return _stop(conn, incident_id, "No patch found for this incident")
    diff = patch_event["payload"].get("diff")
    if not isinstance(diff, str) or not diff.strip():
        return _stop(conn, incident_id, "The patch has no diff to verify")

    if phase == Phase.REMEDIATE:
        transition(conn, incident_id, Phase.VERIFY, reason="starting verification")
        conn.commit()

    patch_id = patch_event["id"]
    checks: list[CheckResult] = []
    provenance = {"source": "verify"}

    def record_check(check: CheckResult) -> None:
        checks.append(check)
        _record(
            conn, incident_id,
            {"type": "check", "patch_event_id": patch_id, **check.model_dump()},
            "observed", provenance,
        )

    try:
        with sandbox_factory() as box:
            provenance = {
                "source": "verify",
                "sandbox_run": box.run_id,
                "shop": _shop_info(box),
            }

            def red() -> CheckResult:
                box.use_checkout(box.build("unpatched", None))
                return probe(RED, box.frontend_url, product_id, required_text=required_text)

            def green() -> CheckResult:
                box.use_checkout(box.build("patched", diff))
                return probe(GREEN, box.frontend_url, product_id)

            def restart() -> CheckResult:
                box.restart_checkout()
                return probe(RESTART, box.frontend_url, product_id)

            # Each later step runs only if the one before it passed.
            for name, action in ((RED, red), (GREEN, green), (RESTART, restart)):
                check = _step(name, action)
                record_check(check)
                if check.result != "pass":
                    break
    except SandboxError as exc:
        # The sandbox could not even be set up, so no check ran.
        if not checks:
            record_check(_sandbox_error(RED, exc))

    report = build_report(patch_id, checks)
    event = _record(
        conn, incident_id,
        {"type": "report", **report.model_dump()},
        REPORT_STATUS[report.verdict], provenance,
    )

    if report.verdict == "checks_passed":
        transition(
            conn, incident_id, Phase.AWAIT_APPROVAL,
            reason="automated checks passed; human sign-off needed",
        )
    elif report.verdict == "failed":
        transition(
            conn, incident_id, Phase.REMEDIATE,
            reason="the failure still occurs with the patch; a new patch is needed",
        )
    # "unverified": stay in VERIFY so the run can be repeated.

    return VerifyOutcome(report=event, verdict=report.verdict)