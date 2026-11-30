import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

CheckName = Literal["reproduce_unpatched", "patched_scenario", "patched_after_restart"]
CheckOutcome = Literal["pass", "fail", "error"]
Verdict = Literal["checks_passed", "failed", "unverified"]

CHECK_ORDER = ("reproduce_unpatched", "patched_scenario", "patched_after_restart")

# What this version does NOT check. Every report states it.
NOT_COVERED = (
    "load ramp and replayed traffic",
    "regression test suite",
    "data integrity",
    "other services not regressed",
)

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]

MAX_EVIDENCE_CHARS = 4000


class CheckResult(BaseModel):
    """One check.

    result meanings:
      pass  = the check behaved as expected. For reproduce_unpatched that means
              the failure WAS reproduced; for the others it means the scenario succeeded.
      fail  = the check ran, but did not behave as expected.
      error = the check could not run (sandbox problem, timeout, and so on).
    """

    model_config = ConfigDict(extra="forbid")

    name: CheckName
    result: CheckOutcome
    detail: Text
    evidence: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def evidence_is_small_json(self):
        try:
            size = len(json.dumps(self.evidence, allow_nan=False))
        except (TypeError, ValueError):
            raise ValueError("evidence must be valid JSON") from None
        if size > MAX_EVIDENCE_CHARS:
            raise ValueError(f"evidence is too large ({size} characters)")
        return self


class VerificationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patch_event_id: int = Field(ge=1)
    verdict: Verdict
    summary: Text
    checks: list[CheckResult] = Field(max_length=len(CHECK_ORDER))
    not_covered: list[str]

    @model_validator(mode="after")
    def no_duplicate_checks(self):
        names = [check.name for check in self.checks]
        if len(names) != len(set(names)):
            raise ValueError("each check may appear only once")
        return self


def decide_verdict(checks: list[CheckResult]) -> tuple[Verdict, str]:
    by_name = {check.name: check for check in checks}

    red = by_name.get("reproduce_unpatched")
    if red is None or red.result == "error":
        return "unverified", (
            "The failure could not be run on the unpatched build, "
            "so no recovery is claimed."
        )
    if red.result == "fail":
        return "unverified", (
            "The failure was not reproduced on the unpatched build, "
            "so the patch cannot be shown to fix it."
        )

    for name, label in (
        ("patched_scenario", "on the patched build"),
        ("patched_after_restart", "on the patched build after a restart"),
    ):
        check = by_name.get(name)
        if check is None or check.result == "error":
            return "unverified", f"The scenario could not be run {label}."
        if check.result == "fail":
            return "failed", f"The failure still occurs {label}."

    return "checks_passed", (
        "The failure was reproduced on the unpatched build and was gone on the "
        "patched build, before and after a restart. Human sign-off is still required."
    )


def build_report(patch_event_id: int, checks: list[CheckResult]) -> VerificationReport:
    ordered = sorted(checks, key=lambda check: CHECK_ORDER.index(check.name))
    verdict, summary = decide_verdict(ordered)
    return VerificationReport(
        patch_event_id=patch_event_id,
        verdict=verdict,
        summary=summary,
        checks=ordered,
        not_covered=list(NOT_COVERED),
    )