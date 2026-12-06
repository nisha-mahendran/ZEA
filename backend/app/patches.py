import hashlib
from pathlib import Path

from pydantic import ValidationError
from psycopg import Connection

from app.code_tools import CodeScope, default_scope
from app.event_store import insert_event
from app.models.event import EventCreate
from app.models.patch import Patch
from app.remediate import _build_diff
from app.safe_paths import UnsafePath, resolve_inside
from app.sandbox import SandboxError, apply_diff
from app.states import Phase


class PatchApplyError(Exception):
    pass


REQUIRED_VERIFICATION_CHECKS = {
    "reproduce_unpatched",
    "patched_scenario",
    "patched_after_restart",
}


def verification_report_passed(report_event: dict | None) -> bool:
    if report_event is None:
        return False
    report = report_event["payload"]
    checks = report.get("checks")
    return (
        report.get("verdict") == "checks_passed"
        and report_event["epistemic_status"] == "verified"
        and isinstance(checks, list)
        and len(checks) == len(REQUIRED_VERIFICATION_CHECKS)
        and all(
            isinstance(check, dict)
            and check.get("result") == "pass"
            and isinstance(check.get("name"), str)
            for check in checks
        )
        and {check["name"] for check in checks} == REQUIRED_VERIFICATION_CHECKS
    )


def file_fingerprints(
    root: Path, allowed_dirs: tuple[str, ...], files: list[str]
) -> dict[str, str]:
    fingerprints = {}
    for relative in files:
        if not isinstance(relative, str):
            raise PatchApplyError("Patch file paths must be text")
        try:
            path = resolve_inside(root, allowed_dirs, relative)
        except (UnsafePath, ValueError) as exc:
            raise PatchApplyError(f"Unsafe patch path {relative!r}: {exc}") from exc
        if not path.is_file():
            raise PatchApplyError(f"Patch file does not exist: {relative}")
        try:
            fingerprints[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError as exc:
            raise PatchApplyError(f"Could not read patch file {relative}: {exc}") from exc
    return fingerprints


def _record_apply_event(
    conn: Connection,
    incident_id: str,
    event_type: str,
    payload: dict,
    actor: str = "zea",
    status: str = "observed",
    kind: str = "message",
) -> dict:
    return insert_event(
        conn,
        incident_id,
        EventCreate(
            actor=actor,
            kind=kind,
            epistemic_status=status,
            payload={"type": event_type, **payload},
            provenance={"source": "website_patch_approval"},
        ),
    )


def apply_verified_patch(conn: Connection, incident_id: str) -> dict:
    phase = conn.execute(
        """
        SELECT payload->>'to' AS phase
        FROM events
        WHERE incident_id = %s AND kind = 'state_transition'
        ORDER BY id DESC
        LIMIT 1
        """,
        (incident_id,),
    ).fetchone()
    if not phase or phase["phase"] != Phase.AWAIT_APPROVAL.value:
        raise PatchApplyError("The incident is not awaiting approval")

    cycle = conn.execute(
        """
        SELECT id
        FROM events
        WHERE incident_id = %s
          AND kind = 'message'
          AND payload->>'type' = 'investigation_cycle_started'
        ORDER BY id DESC
        LIMIT 1
        """,
        (incident_id,),
    ).fetchone()
    cycle_id = cycle["id"] if cycle else 0
    patch_event = conn.execute(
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
        (incident_id, cycle_id),
    ).fetchone()
    if patch_event is None:
        raise PatchApplyError("No patch is available in the current investigation")

    patch_payload = patch_event["payload"]
    already_applied = conn.execute(
        """
        SELECT 1
        FROM events
        WHERE incident_id = %s
          AND kind = 'message'
          AND payload->>'type' = 'patch_applied'
          AND payload->>'patch_event_id' = %s
        LIMIT 1
        """,
        (incident_id, str(patch_event["id"])),
    ).fetchone()
    if already_applied:
        raise PatchApplyError("This patch has already been applied")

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
        (incident_id, str(patch_event["id"])),
    ).fetchone()
    if report_event is None:
        raise PatchApplyError("This patch has no verification report")
    if not verification_report_passed(report_event):
        raise PatchApplyError("The patch has not passed all verification checks")

    raw_files = patch_payload.get("files")
    if (
        not isinstance(raw_files, list)
        or not raw_files
        or not all(isinstance(path, str) for path in raw_files)
    ):
        raise PatchApplyError("The patch has no safe file list")

    shop = report_event["provenance"].get("shop", {})
    expected_hashes = shop.get("file_sha256") if isinstance(shop, dict) else None
    if not isinstance(expected_hashes, dict) or set(expected_hashes) != set(raw_files):
        raise PatchApplyError(
            "The verification report is missing source fingerprints; verify the patch again"
        )

    settings_scope = default_scope()
    try:
        actual_hashes = file_fingerprints(
            settings_scope.root, settings_scope.allowed_dirs, raw_files
        )
    except PatchApplyError:
        raise
    if actual_hashes != expected_hashes:
        raise PatchApplyError(
            "A source file changed after verification; verify the patch again"
        )

    raw_patch = {
        key: patch_payload.get(key)
        for key in ("summary", "diagnosis_event_id", "edits", "risk_notes")
    }
    try:
        patch = Patch.model_validate(raw_patch)
    except ValidationError as exc:
        raise PatchApplyError("The stored patch is invalid and cannot be applied") from exc

    diagnosis = conn.execute(
        """
        SELECT id, payload
        FROM events
        WHERE incident_id = %s
          AND id = %s
          AND kind = 'message'
          AND payload->>'type' = 'diagnosis'
        """,
        (incident_id, patch.diagnosis_event_id),
    ).fetchone()
    if diagnosis is None:
        raise PatchApplyError("The diagnosis linked to this patch is missing")

    citations = diagnosis["payload"].get("citations")
    if not isinstance(citations, list):
        raise PatchApplyError("The linked diagnosis has no code citations")
    cited = {
        citation.get("path")
        for citation in citations
        if isinstance(citation, dict) and isinstance(citation.get("path"), str)
    }
    problems, checked_diff, checked_files = _build_diff(
        CodeScope(settings_scope.root, settings_scope.allowed_dirs),
        patch,
        cited,
        diagnosis["id"],
    )
    if problems:
        raise PatchApplyError("Patch safety check failed: " + "; ".join(problems[:3]))
    if checked_diff != patch_payload.get("diff") or set(checked_files) != set(raw_files):
        raise PatchApplyError(
            "The stored diff does not match the currently validated patch"
        )

    current_hashes = file_fingerprints(
        settings_scope.root, settings_scope.allowed_dirs, raw_files
    )
    if current_hashes != expected_hashes:
        raise PatchApplyError(
            "A source file changed during approval; verify the patch again"
        )

    approval = _record_apply_event(
        conn,
        incident_id,
        "patch_approval",
        {
            "decision": "approved",
            "patch_event_id": patch_event["id"],
            "verification_event_id": report_event["id"],
        },
        actor="human:local",
        status="human_claim",
        kind="approval",
    )
    conn.commit()

    try:
        apply_diff(settings_scope.root, checked_diff)
    except SandboxError as exc:
        _record_apply_event(
            conn,
            incident_id,
            "patch_apply_failed",
            {"patch_event_id": patch_event["id"], "reason": str(exc)[:1000]},
        )
        conn.commit()
        raise PatchApplyError(str(exc)) from exc

    applied = _record_apply_event(
        conn,
        incident_id,
        "patch_applied",
        {
            "patch_event_id": patch_event["id"],
            "approval_event_id": approval["id"],
            "files": checked_files,
            "file_sha256": file_fingerprints(
                settings_scope.root, settings_scope.allowed_dirs, checked_files
            ),
        },
    )
    conn.commit()
    return applied
