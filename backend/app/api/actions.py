from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel
from psycopg import Connection

from app.code_tools import default_scope
from app.config import settings
from app.db import get_connection
from app.deployment import DeploymentError, patch_is_applied, rebuild_checkout
from app.event_store import insert_event
from app.github import (
    create_pull_request,
    incident_branch_name,
    prepare_resolve_branch,
)
from app.gather import gather_context
from app.hypothesize import generate_hypotheses
from app.investigate import investigate
from app.investigation_cycle import (
    CYCLE_EVENT_TYPE,
    MAX_REINVESTIGATIONS,
    latest_alert_event,
    latest_cycle,
    new_firing_episode,
    reinvestigation_rounds,
)
from app.models.event import EventCreate
from app.patches import (
    PatchApplyError,
    apply_verified_patch,
    file_fingerprints,
    verification_report_passed,
)
from app.reports import build_incident_report
from app.remediate import remediate
from app.state_machine import get_current_phase, transition
from app.states import Phase
from app.verify import verify

router = APIRouter(prefix="/incidents/{incident_id}/actions", tags=["actions"])

INVESTIGATION_STEPS = {
    Phase.DETECT: gather_context,
    Phase.HYPOTHESIZE: generate_hypotheses,
    Phase.INVESTIGATE: investigate,
    Phase.DIAGNOSE: remediate,
}
INVESTIGATION_PHASES = set(INVESTIGATION_STEPS)
VERIFICATION_PHASES = {Phase.REMEDIATE, Phase.VERIFY}
STALE_ACTION_AFTER = timedelta(hours=1)


class ActionAccepted(BaseModel):
    action_id: str
    action: str
    status: str


class RedeployAvailability(BaseModel):
    eligible: bool
    patch_event_id: int | None = None
    reason: str | None = None


def _record_action(
    conn: Connection,
    incident_id: str,
    action_id: str,
    event_type: str,
    details: dict,
) -> dict:
    return insert_event(
        conn,
        incident_id,
        EventCreate(
            actor="zea",
            kind="message",
            epistemic_status="observed",
            payload={"type": event_type, "action_id": action_id, **details},
            provenance={"source": "website_action"},
        ),
    )


def _latest_action_event(conn: Connection, incident_id: str) -> dict | None:
    return conn.execute(
        """
        SELECT id, ts, payload
        FROM events
        WHERE incident_id = %s
          AND kind = 'message'
          AND payload->>'type' IN ('action_started', 'action_finished', 'action_failed')
        ORDER BY id DESC
        LIMIT 1
        """,
        (incident_id,),
    ).fetchone()


def _latest_patch(conn: Connection, incident_id: str) -> dict | None:
    cycle = latest_cycle(conn, incident_id)
    if cycle:
        return conn.execute(
            """
            SELECT id, payload
            FROM events
            WHERE incident_id = %s
              AND kind = 'message'
              AND payload->>'type' = 'patch'
              AND id > %s
            ORDER BY id DESC
            LIMIT 1
            """,
            (incident_id, cycle["id"]),
        ).fetchone()
    return conn.execute(
        """
        SELECT id, payload
        FROM events
        WHERE incident_id = %s
          AND kind = 'message'
          AND payload->>'type' = 'patch'
        ORDER BY id DESC
        LIMIT 1
        """,
        (incident_id,),
    ).fetchone()


def _latest_failed_verification(
    conn: Connection, incident_id: str, patch_event_id: int
) -> dict | None:
    report = conn.execute(
        """
        SELECT id, payload
        FROM events
        WHERE incident_id = %s
          AND kind = 'verification'
          AND payload->>'type' = 'report'
          AND payload->>'patch_event_id' = %s
        ORDER BY id DESC
        LIMIT 1
        """,
        (incident_id, str(patch_event_id)),
    ).fetchone()
    if report is None or report["payload"].get("verdict") != "failed":
        return None
    return report


def _reinvestigation_ready(
    conn: Connection, incident_id: str, phase: Phase
) -> bool:
    if phase not in (Phase.DIAGNOSE, Phase.REMEDIATE):
        return False

    patch = _latest_patch(conn, incident_id)
    if patch and _latest_failed_verification(conn, incident_id, patch["id"]):
        return True

    unavailable = conn.execute(
        """
        SELECT id
        FROM events
        WHERE incident_id = %s
          AND kind = 'message'
          AND payload->>'type' = 'patch_not_possible'
        ORDER BY id DESC
        LIMIT 1
        """,
        (incident_id,),
    ).fetchone()
    if unavailable is None:
        return False

    if phase == Phase.REMEDIATE:
        return patch is None or unavailable["id"] > patch["id"]

    diagnosis = conn.execute(
        """
        SELECT id
        FROM events
        WHERE incident_id = %s
          AND kind = 'message'
          AND payload->>'type' = 'diagnosis'
        ORDER BY id DESC
        LIMIT 1
        """,
        (incident_id,),
    ).fetchone()
    return diagnosis is None or unavailable["id"] > diagnosis["id"]


def _patch_resolution_records(
    conn: Connection, incident_id: str, patch_event_id: int
) -> dict[str, dict | None]:
    patch_id = str(patch_event_id)
    queries = {
        "approval": ("approval", "patch_approval"),
        "applied": ("message", "patch_applied"),
        "pull_request": ("message", "pull_request_created"),
        "report": ("report", "incident_handoff"),
    }
    return {
        name: conn.execute(
            """
            SELECT id, payload, provenance, epistemic_status
            FROM events
            WHERE incident_id = %s
              AND kind = %s
              AND payload->>'type' = %s
              AND payload->>'patch_event_id' = %s
            ORDER BY id DESC
            LIMIT 1
            """,
            (incident_id, kind, event_type, patch_id),
        ).fetchone()
        for name, (kind, event_type) in queries.items()
    }


def _redeploy_availability(
    conn: Connection, incident_id: str
) -> RedeployAvailability:
    latest_alert = conn.execute(
        """
        SELECT payload
        FROM events
        WHERE incident_id = %s AND kind = 'alert'
        ORDER BY id DESC
        LIMIT 1
        """,
        (incident_id,),
    ).fetchone()
    if latest_alert is None or latest_alert["payload"].get("status") != "firing":
        return RedeployAvailability(
            eligible=False, reason="Redeployment is available only for a firing alert"
        )

    scope = default_scope()
    patch_events = conn.execute(
        """
        SELECT id, payload
        FROM events
        WHERE incident_id = %s
          AND kind = 'message'
          AND payload->>'type' = 'patch'
        ORDER BY id DESC
        """,
        (incident_id,),
    ).fetchall()
    for patch_event in patch_events:
        patch_event_id = patch_event["id"]
        event_id = str(patch_event_id)
        approval = conn.execute(
            """
            SELECT id, payload
            FROM events
            WHERE incident_id = %s
              AND kind = 'approval'
              AND actor = 'human:local'
              AND payload->>'type' = 'patch_approval'
              AND payload->>'decision' = 'approved'
              AND payload->>'patch_event_id' = %s
            ORDER BY id DESC
            LIMIT 1
            """,
            (incident_id, event_id),
        ).fetchone()
        if approval is None:
            continue
        try:
            verification_event_id = int(
                approval["payload"]["verification_event_id"]
            )
        except (KeyError, TypeError, ValueError):
            continue
        report_event = conn.execute(
            """
            SELECT id, payload, epistemic_status
            FROM events
            WHERE incident_id = %s
              AND id = %s
              AND kind = 'verification'
              AND payload->>'type' = 'report'
              AND payload->>'patch_event_id' = %s
            """,
            (incident_id, verification_event_id, event_id),
        ).fetchone()
        if not verification_report_passed(report_event):
            continue

        applied = conn.execute(
            """
            SELECT id
            FROM events
            WHERE incident_id = %s
              AND kind = 'message'
              AND actor = 'zea'
              AND payload->>'type' = 'patch_applied'
              AND payload->>'patch_event_id' = %s
              AND payload->>'approval_event_id' = %s
            LIMIT 1
            """,
            (incident_id, event_id, str(approval["id"])),
        ).fetchone()
        if applied is None:
            continue

        deployed = conn.execute(
            """
            SELECT id
            FROM events
            WHERE incident_id = %s
              AND kind = 'message'
              AND payload->>'type' = 'deployment_succeeded'
              AND payload->>'patch_event_id' = %s
            LIMIT 1
            """,
            (incident_id, event_id),
        ).fetchone()
        if deployed is not None:
            return RedeployAvailability(
                eligible=False, patch_event_id=patch_event_id
            )

        patch_payload = patch_event["payload"]
        diff = patch_payload.get("diff")
        files = patch_payload.get("files")
        if (
            not isinstance(diff, str)
            or not diff.strip()
            or not isinstance(files, list)
            or not files
            or not all(isinstance(path, str) for path in files)
        ):
            return RedeployAvailability(
                eligible=False,
                patch_event_id=patch_event_id,
                reason="The approved patch is missing its source diff or file list",
            )
        try:
            file_fingerprints(scope.root, scope.allowed_dirs, files)
            source_matches = patch_is_applied(scope.root, diff)
        except (PatchApplyError, DeploymentError) as exc:
            return RedeployAvailability(
                eligible=False, patch_event_id=patch_event_id, reason=str(exc)
            )
        if not source_matches:
            return RedeployAvailability(
                eligible=False,
                patch_event_id=patch_event_id,
                reason="The approved patch no longer matches the source; investigate before redeploying",
            )
        return RedeployAvailability(
            eligible=True, patch_event_id=patch_event_id
        )

    return RedeployAvailability(
        eligible=False,
        reason="No patch has passed verification, been approved, and been applied",
    )


def _action_summary(outcome) -> dict:
    summary = {}
    for name in ("error", "insufficient_reason", "cannot_patch_reason", "verdict"):
        value = getattr(outcome, name, None)
        if value:
            summary[name] = str(value)[:1000]
    return summary


def _run_investigation(incident_id: str) -> dict:
    while True:
        with get_connection() as conn:
            phase = get_current_phase(conn, incident_id)
        step = INVESTIGATION_STEPS.get(phase)
        if step is None:
            return {"status": "completed", "phase": phase.value}

        with get_connection() as conn:
            outcome = step(conn, incident_id)

        with get_connection() as conn:
            next_phase = get_current_phase(conn, incident_id)
        if next_phase == phase:
            summary = _action_summary(outcome)
            summary.setdefault(
                "reason", "The flow stopped without advancing the incident phase."
            )
            summary.update({"status": "stopped", "phase": next_phase.value})
            return summary


def _run_action(incident_id: str, action_id: str, action: str) -> None:
    try:
        if action == "investigate":
            result = _run_investigation(incident_id)
        elif action == "reinvestigate":
            result = _run_investigation(incident_id)
            with get_connection() as conn:
                phase = get_current_phase(conn, incident_id)
                rounds = reinvestigation_rounds(conn, incident_id)
                if (
                    rounds >= MAX_REINVESTIGATIONS
                    and phase not in (Phase.REMEDIATE, Phase.AWAIT_APPROVAL, Phase.ESCALATED)
                ):
                    transition(
                        conn,
                        incident_id,
                        Phase.ESCALATED,
                        reason=(
                            "no verified fix after "
                            f"{MAX_REINVESTIGATIONS} fresh investigations; handing off to a human"
                        ),
                    )
                    result.update(
                        {"status": "escalated", "phase": Phase.ESCALATED.value}
                    )
        else:
            with get_connection() as conn:
                outcome = verify(conn, incident_id)
                result = _action_summary(outcome)
                result.update(
                    {
                        "status": outcome.verdict or "stopped",
                        "phase": get_current_phase(conn, incident_id).value,
                    }
                )
        with get_connection() as conn:
            _record_action(conn, incident_id, action_id, "action_finished", result)
    except Exception as exc:
        with get_connection() as conn:
            _record_action(
                conn,
                incident_id,
                action_id,
                "action_failed",
                {"error": str(exc)[:1000]},
            )


def _run_apply_action(incident_id: str, action_id: str) -> None:
    try:
        with get_connection() as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))", (incident_id,)
            )
            phase = get_current_phase(conn, incident_id)
            if phase not in (Phase.AWAIT_APPROVAL, Phase.RESOLVE):
                raise PatchApplyError(
                    f"Patch resolution cannot run in phase {phase.value}"
                )
            patch_event = _latest_patch(conn, incident_id)
            if patch_event is None:
                raise PatchApplyError("No patch is available for this incident")
            patch_event_id = patch_event["id"]
            report_event = conn.execute(
                """
                SELECT id, payload, provenance, epistemic_status
                FROM events
                WHERE incident_id = %s
                  AND kind = 'verification'
                  AND payload->>'type' = 'report'
                  AND payload->>'patch_event_id' = %s
                ORDER BY id DESC
                LIMIT 1
                """,
                (incident_id, str(patch_event_id)),
            ).fetchone()
            if report_event is None:
                raise PatchApplyError("This patch has no verification report")
            if not verification_report_passed(report_event):
                raise PatchApplyError("The patch has not passed all verification checks")
            records = _patch_resolution_records(conn, incident_id, patch_event_id)
            if phase == Phase.RESOLVE and (
                records["approval"] is None or records["applied"] is None
            ):
                raise PatchApplyError(
                    "The Resolve phase is missing its recorded human approval or applied patch"
                )
            if records["report"] is not None:
                raise PatchApplyError("The incident handoff report is already recorded")

        root = default_scope().root
        token = settings.github_token.get_secret_value()
        target = prepare_resolve_branch(
            root,
            incident_branch_name(incident_id, patch_event_id),
            token,
            resume=phase == Phase.RESOLVE,
        )

        if phase == Phase.AWAIT_APPROVAL:
            with get_connection() as conn:
                conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s))", (incident_id,)
                )
                if get_current_phase(conn, incident_id) != Phase.AWAIT_APPROVAL:
                    raise PatchApplyError(
                        "The incident phase changed before the approved patch could be applied"
                    )
                current_records = _patch_resolution_records(
                    conn, incident_id, patch_event_id
                )
                approval_record = current_records["approval"]
                applied_record = current_records["applied"]
                if (approval_record is None) != (applied_record is None):
                    raise PatchApplyError(
                        "Approval and patch application records are incomplete; escalate for review"
                    )
                if approval_record is not None and applied_record is not None:
                    approval_payload = approval_record["payload"]
                    if (
                        approval_payload.get("decision") != "approved"
                        or str(approval_payload.get("patch_event_id"))
                        != str(patch_event_id)
                        or str(applied_record["payload"].get("patch_event_id"))
                        != str(patch_event_id)
                    ):
                        raise PatchApplyError(
                            "Recorded approval does not match the current patch; escalate for review"
                        )
                    applied = applied_record
                else:
                    applied = apply_verified_patch(conn, incident_id)
                    patch_event_id = applied["payload"]["patch_event_id"]
                verification_event_id = report_event["id"]
                transition(
                    conn,
                    incident_id,
                    Phase.RESOLVE,
                    reason="Human approved the verified patch; publishing it for review",
                )
                _record_action(
                    conn,
                    incident_id,
                    action_id,
                    "deployment_started",
                    {"service": "checkout", "patch_event_id": patch_event_id},
                )
        else:
            applied_record = records["applied"]
            if applied_record is None:
                raise PatchApplyError("The approved patch has not been applied")
            applied = applied_record
            verification_event_id = report_event["id"]
            with get_connection() as conn:
                _record_action(
                    conn,
                    incident_id,
                    action_id,
                    "deployment_started",
                    {"service": "checkout", "patch_event_id": patch_event_id},
                )

        expected_file_hashes = applied["payload"].get("file_sha256")
        files = patch_event["payload"].get("files")
        if not isinstance(files, list) or not all(
            isinstance(path, str) for path in files
        ):
            raise PatchApplyError("The verified patch has no usable file list")
        if not isinstance(expected_file_hashes, dict):
            raise PatchApplyError(
                "The applied patch is missing its file fingerprints; escalate for review"
            )

        try:
            deployment = rebuild_checkout(root)
        except DeploymentError as exc:
            reason = str(exc)[:1000]
            with get_connection() as conn:
                _record_action(
                    conn,
                    incident_id,
                    action_id,
                    "deployment_failed",
                    {
                        "service": "checkout",
                        "patch_event_id": patch_event_id,
                        "error": reason,
                    },
                )
                _record_action(
                    conn,
                    incident_id,
                    action_id,
                    "action_failed",
                    {"error": f"Patch was applied, but checkout rebuild failed: {reason}"},
                )
            return

        with get_connection() as conn:
            _record_action(
                conn,
                incident_id,
                action_id,
                "deployment_succeeded",
                {"patch_event_id": patch_event_id, **deployment},
            )

        pull_request = create_pull_request(
            root,
            target,
            incident_id,
            patch_event_id,
            verification_event_id,
            files,
            expected_file_hashes,
            token,
        )
        with get_connection() as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))", (incident_id,)
            )
            if get_current_phase(conn, incident_id) != Phase.RESOLVE:
                raise PatchApplyError(
                    "The incident phase changed before the pull request was recorded"
                )
            pr_event = insert_event(
                conn,
                incident_id,
                EventCreate(
                    actor="zea",
                    kind="message",
                    epistemic_status="observed",
                    payload={
                        "type": "pull_request_created",
                        "patch_event_id": patch_event_id,
                        "verification_event_id": verification_event_id,
                        **asdict(pull_request),
                    },
                    provenance={"source": "github_api", "url": pull_request.url},
                ),
            )
            transition(
                conn,
                incident_id,
                Phase.REPORT,
                reason="The approved patch is published as a pull request; writing incident handoff",
            )
            events = conn.execute(
                """
                SELECT id, kind, payload, epistemic_status, provenance
                FROM events
                WHERE incident_id = %s
                ORDER BY id
                """,
                (incident_id,),
            ).fetchall()
            handoff = build_incident_report(
                incident_id=incident_id,
                events=events,
                patch_event_id=patch_event_id,
                verification_event_id=verification_event_id,
                pull_request=asdict(pull_request),
                checkout_health=str(deployment.get("health", "unknown")),
            )
            handoff["source_event_ids"] = sorted(
                set(handoff["source_event_ids"] + [pr_event["id"]])
            )
            report = insert_event(
                conn,
                incident_id,
                EventCreate(
                    actor="zea",
                    kind="report",
                    epistemic_status="inferred",
                    payload=handoff,
                    provenance={
                        "source": "incident_event_log",
                        "event_ids": handoff["source_event_ids"],
                    },
                ),
            )
            _record_action(
                conn,
                incident_id,
                action_id,
                "action_finished",
                {
                    "status": "pr_created_report_recorded",
                    "phase": Phase.REPORT.value,
                    "patch_event_id": patch_event_id,
                    "pull_request_number": pull_request.number,
                    "pull_request_url": pull_request.url,
                    "report_event_id": report["id"],
                    **deployment,
                },
            )
    except Exception as exc:
        with get_connection() as conn:
            _record_action(
                conn,
                incident_id,
                action_id,
                "action_failed",
                {"error": str(exc)[:1000]},
            )


def _start_apply_action(
    incident_id: str, background_tasks: BackgroundTasks
) -> ActionAccepted:
    action_id = str(uuid4())
    with get_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (incident_id,))
        has_alert = conn.execute(
            "SELECT EXISTS(SELECT 1 FROM events WHERE incident_id = %s AND kind = 'alert')",
            (incident_id,),
        ).fetchone()["exists"]
        if not has_alert:
            raise HTTPException(status_code=404, detail="No alert found for this incident")
        phase = get_current_phase(conn, incident_id)
        latest = _latest_action_event(conn, incident_id)
        if latest and latest["payload"].get("type") == "action_started":
            started_at = latest["ts"]
            if datetime.now(timezone.utc) - started_at < STALE_ACTION_AFTER:
                raise HTTPException(status_code=409, detail="An action is already running")

        if phase not in (Phase.AWAIT_APPROVAL, Phase.RESOLVE):
            raise HTTPException(
                status_code=409,
                detail=f"Patch application cannot run in phase {phase.value}",
            )
        if phase == Phase.RESOLVE:
            patch_event = _latest_patch(conn, incident_id)
            if patch_event is None:
                raise HTTPException(
                    status_code=409,
                    detail="Resolve cannot continue without a recorded patch",
                )
            records = _patch_resolution_records(conn, incident_id, patch_event["id"])
            if records["approval"] is None or records["applied"] is None:
                raise HTTPException(
                    status_code=409,
                    detail="Resolve cannot continue without approval and patch application",
                )

        _record_action(
            conn,
            incident_id,
            action_id,
            "action_started",
            {"action": "apply", "phase": phase.value},
        )

    background_tasks.add_task(_run_apply_action, incident_id, action_id)
    return ActionAccepted(action_id=action_id, action="apply", status="running")


def _run_redeploy_action(
    incident_id: str, action_id: str, patch_event_id: int
) -> None:
    try:
        with get_connection() as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))", (incident_id,)
            )
            availability = _redeploy_availability(conn, incident_id)
            if (
                not availability.eligible
                or availability.patch_event_id != patch_event_id
            ):
                raise DeploymentError(
                    availability.reason
                    or "The approved patch is no longer eligible for redeployment"
                )
            _record_action(
                conn,
                incident_id,
                action_id,
                "deployment_started",
                {"service": "checkout", "patch_event_id": patch_event_id},
            )
    except Exception as exc:
        with get_connection() as conn:
            _record_action(
                conn,
                incident_id,
                action_id,
                "action_failed",
                {"error": f"Could not start checkout redeployment: {str(exc)[:1000]}"},
            )
        return

    try:
        deployment = rebuild_checkout(default_scope().root)
    except Exception as exc:
        reason = str(exc)[:1000]
        with get_connection() as conn:
            _record_action(
                conn,
                incident_id,
                action_id,
                "deployment_failed",
                {
                    "service": "checkout",
                    "patch_event_id": patch_event_id,
                    "error": reason,
                },
            )
            _record_action(
                conn,
                incident_id,
                action_id,
                "action_failed",
                {"error": f"Checkout redeployment failed: {reason}"},
            )
        return

    try:
        with get_connection() as conn:
            _record_action(
                conn,
                incident_id,
                action_id,
                "deployment_succeeded",
                {"patch_event_id": patch_event_id, **deployment},
            )
            _record_action(
                conn,
                incident_id,
                action_id,
                "action_finished",
                {
                    "status": "restarted_healthy",
                    "patch_event_id": patch_event_id,
                    **deployment,
                },
            )
    except Exception as exc:
        with get_connection() as conn:
            _record_action(
                conn,
                incident_id,
                action_id,
                "action_failed",
                {
                    "error": (
                        "Checkout passed its health check, but the result could not "
                        f"be recorded: {str(exc)[:1000]}"
                    )
                },
            )


def _start_redeploy_action(
    incident_id: str, background_tasks: BackgroundTasks
) -> ActionAccepted:
    action_id = str(uuid4())
    with get_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (incident_id,))
        availability = _redeploy_availability(conn, incident_id)
        if not availability.eligible or availability.patch_event_id is None:
            raise HTTPException(
                status_code=409,
                detail=availability.reason or "No approved patch is ready to redeploy",
            )

        latest = _latest_action_event(conn, incident_id)
        if latest and latest["payload"].get("type") == "action_started":
            started_at = latest["ts"]
            if datetime.now(timezone.utc) - started_at < STALE_ACTION_AFTER:
                raise HTTPException(
                    status_code=409, detail="An action is already running"
                )

        insert_event(
            conn,
            incident_id,
            EventCreate(
                actor="human:local",
                kind="approval",
                epistemic_status="human_claim",
                payload={
                    "type": "deployment_approval",
                    "decision": "approved",
                    "service": "checkout",
                    "patch_event_id": availability.patch_event_id,
                    "action_id": action_id,
                },
                provenance={"source": "website_redeploy_confirmation"},
            ),
        )
        _record_action(
            conn,
            incident_id,
            action_id,
            "action_started",
            {
                "action": "redeploy",
                "patch_event_id": availability.patch_event_id,
            },
        )

    background_tasks.add_task(
        _run_redeploy_action,
        incident_id,
        action_id,
        availability.patch_event_id,
    )
    return ActionAccepted(action_id=action_id, action="redeploy", status="running")


@router.get("/redeploy", response_model=RedeployAvailability)
def get_redeploy_availability(incident_id: str) -> RedeployAvailability:
    with get_connection() as conn:
        return _redeploy_availability(conn, incident_id)


@router.post("/{action}", response_model=ActionAccepted, status_code=202)
def start_action(
    incident_id: str,
    action: str,
    background_tasks: BackgroundTasks,
) -> ActionAccepted:
    if action not in (
        "investigate",
        "reinvestigate",
        "verify",
        "apply",
        "redeploy",
    ):
        raise HTTPException(status_code=404, detail="Unknown incident action")
    if action == "apply":
        return _start_apply_action(incident_id, background_tasks)
    if action == "redeploy":
        return _start_redeploy_action(incident_id, background_tasks)

    action_id = str(uuid4())
    with get_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (incident_id,))

        has_alert = conn.execute(
            "SELECT EXISTS(SELECT 1 FROM events WHERE incident_id = %s AND kind = 'alert')",
            (incident_id,),
        ).fetchone()["exists"]
        if not has_alert:
            raise HTTPException(status_code=404, detail="No alert found for this incident")

        latest = _latest_action_event(conn, incident_id)
        if latest and latest["payload"].get("type") == "action_started":
            started_at = latest["ts"]
            if datetime.now(timezone.utc) - started_at < STALE_ACTION_AFTER:
                raise HTTPException(status_code=409, detail="An action is already running")

        phase = get_current_phase(conn, incident_id)
        if action == "investigate":
            episode = None
            if phase == Phase.AWAIT_APPROVAL:
                episode = new_firing_episode(conn, incident_id)
                if episode is None:
                    raise HTTPException(
                        status_code=409,
                        detail="No new firing episode is available to investigate",
                    )
            elif phase not in INVESTIGATION_PHASES:
                raise HTTPException(
                    status_code=409,
                    detail=f"Investigation cannot run in phase {phase.value}",
                )

            if phase == Phase.DETECT or episode is not None:
                alert_event = episode or latest_alert_event(conn, incident_id)
                cycle_payload = {
                    "type": CYCLE_EVENT_TYPE,
                    "action_id": action_id,
                    "alert_event_id": alert_event["id"] if alert_event else None,
                    "startsAt": (
                        alert_event["payload"].get("startsAt") if alert_event else None
                    ),
                }
                insert_event(
                    conn,
                    incident_id,
                    EventCreate(
                        actor="zea",
                        kind="message",
                        epistemic_status="observed",
                        payload=cycle_payload,
                        provenance={"source": "website_action"},
                    ),
                )
                if episode is not None:
                    transition(
                        conn,
                        incident_id,
                        Phase.DETECT,
                        reason="starting a new investigation for a new alert firing",
                    )
        if action == "reinvestigate":
            if not _reinvestigation_ready(conn, incident_id, phase):
                raise HTTPException(
                    status_code=409,
                    detail="Re-investigation requires a failed or unsupported patch",
                )
            rounds = reinvestigation_rounds(conn, incident_id)
            if rounds >= MAX_REINVESTIGATIONS:
                raise HTTPException(
                    status_code=409,
                    detail="The re-investigation limit is exhausted; escalate to a human",
                )
            insert_event(
                conn,
                incident_id,
                EventCreate(
                    actor="zea",
                    kind="message",
                    epistemic_status="observed",
                    payload={
                        "type": "reinvestigation_started",
                        "action_id": action_id,
                        "round": rounds + 1,
                    },
                    provenance={"source": "website_action"},
                ),
            )
            transition(
                conn,
                incident_id,
                Phase.HYPOTHESIZE,
                reason="the previous fix was unsupported or failed; revisiting the evidence",
            )
        if action == "verify":
            if phase not in VERIFICATION_PHASES:
                raise HTTPException(
                    status_code=409,
                    detail=f"Verification cannot run in phase {phase.value}",
                )
            patch = _latest_patch(conn, incident_id)
            diff = patch["payload"].get("diff") if patch else None
            if not isinstance(diff, str) or not diff.strip():
                raise HTTPException(
                    status_code=409,
                    detail="No patch with a diff is ready to verify",
                )
            if phase == Phase.REMEDIATE and patch is not None and _latest_failed_verification(
                conn, incident_id, patch["id"]
            ):
                raise HTTPException(
                    status_code=409,
                    detail="This patch already failed verification; re-investigate instead",
                )
        _record_action(
            conn,
            incident_id,
            action_id,
            "action_started",
            {"action": action, "phase": phase.value},
        )

    background_tasks.add_task(_run_action, incident_id, action_id, action)
    return ActionAccepted(action_id=action_id, action=action, status="running")
