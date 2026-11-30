import json
from itertools import product

import pytest
from pydantic import ValidationError

from app.models.verification import (
    CHECK_ORDER,
    NOT_COVERED,
    CheckResult,
    VerificationReport,
    build_report,
    decide_verdict,
)

RED, SCENARIO, RESTART = CHECK_ORDER


def check(name, result, detail="ok", **evidence):
    return CheckResult(name=name, result=result, detail=detail, evidence=evidence)


def all_pass():
    return [check(name, "pass") for name in CHECK_ORDER]


# ------------------------------------------------------------ verdict rules


def test_all_checks_passing_gives_checks_passed():
    verdict, summary = decide_verdict(all_pass())

    assert verdict == "checks_passed"
    assert "sign-off is still required" in summary


def test_failure_not_reproduced_is_unverified():
    checks = [check(RED, "fail"), check(SCENARIO, "pass"), check(RESTART, "pass")]

    verdict, summary = decide_verdict(checks)

    assert verdict == "unverified"
    assert "was not reproduced" in summary


def test_red_check_error_is_unverified():
    checks = [check(RED, "error"), check(SCENARIO, "pass"), check(RESTART, "pass")]

    verdict, summary = decide_verdict(checks)

    assert verdict == "unverified"
    assert "could not be run" in summary


def test_missing_red_check_is_unverified():
    verdict, summary = decide_verdict([check(SCENARIO, "pass"), check(RESTART, "pass")])

    assert verdict == "unverified"
    assert "could not be run on the unpatched build" in summary


def test_red_decides_even_when_patched_checks_fail():
    # Without a reproduction we cannot call a failing patch "failed" either.
    checks = [check(RED, "fail"), check(SCENARIO, "fail"), check(RESTART, "fail")]

    verdict, _ = decide_verdict(checks)

    assert verdict == "unverified"


def test_failure_on_patched_build_is_failed():
    checks = [check(RED, "pass"), check(SCENARIO, "fail"), check(RESTART, "pass")]

    verdict, summary = decide_verdict(checks)

    assert verdict == "failed"
    assert "still occurs on the patched build." in summary
    assert "after a restart" not in summary


def test_failure_after_restart_is_failed():
    checks = [check(RED, "pass"), check(SCENARIO, "pass"), check(RESTART, "fail")]

    verdict, summary = decide_verdict(checks)

    assert verdict == "failed"
    assert "after a restart" in summary


def test_scenario_failure_wins_over_restart_error():
    checks = [check(RED, "pass"), check(SCENARIO, "fail"), check(RESTART, "error")]

    verdict, _ = decide_verdict(checks)

    assert verdict == "failed"


def test_patched_scenario_error_is_unverified():
    checks = [check(RED, "pass"), check(SCENARIO, "error"), check(RESTART, "pass")]

    verdict, summary = decide_verdict(checks)

    assert verdict == "unverified"
    assert "could not be run on the patched build." in summary


def test_restart_error_is_unverified():
    checks = [check(RED, "pass"), check(SCENARIO, "pass"), check(RESTART, "error")]

    verdict, summary = decide_verdict(checks)

    assert verdict == "unverified"
    assert "after a restart" in summary


def test_missing_patched_checks_is_unverified():
    verdict, _ = decide_verdict([check(RED, "pass")])

    assert verdict == "unverified"


def test_missing_restart_check_is_unverified():
    verdict, _ = decide_verdict([check(RED, "pass"), check(SCENARIO, "pass")])

    assert verdict == "unverified"


def test_only_a_fully_passing_set_gives_checks_passed():
    # Every combination of the three outcomes, for the three checks (27 cases).
    for combo in product(("pass", "fail", "error"), repeat=3):
        checks = [check(name, result) for name, result in zip(CHECK_ORDER, combo)]

        verdict, _ = decide_verdict(checks)

        assert verdict in {"checks_passed", "failed", "unverified"}
        assert (verdict == "checks_passed") == (combo == ("pass", "pass", "pass")), combo
        if verdict == "failed":
            # "Failed" is only possible once the failure was really reproduced.
            assert combo[0] == "pass", combo


# ----------------------------------------------------------- report builder


def test_build_report_puts_checks_in_order():
    shuffled = [check(RESTART, "pass"), check(RED, "pass"), check(SCENARIO, "pass")]

    report = build_report(7, shuffled)

    assert [c.name for c in report.checks] == list(CHECK_ORDER)
    assert report.verdict == "checks_passed"


def test_report_always_lists_what_is_not_covered():
    report = build_report(7, all_pass())

    assert report.not_covered == list(NOT_COVERED)
    assert "load ramp and replayed traffic" in report.not_covered
    assert len(report.not_covered) > 0


def test_report_keeps_the_patch_event_id():
    assert build_report(42, all_pass()).patch_event_id == 42


def test_patch_event_id_must_be_positive():
    with pytest.raises(ValidationError):
        build_report(0, all_pass())


def test_duplicate_checks_are_rejected():
    with pytest.raises(ValidationError):
        build_report(7, [check(RED, "pass"), check(RED, "fail")])


def test_report_cannot_have_a_verdict_of_resolved():
    with pytest.raises(ValidationError):
        VerificationReport(
            patch_event_id=1,
            verdict="resolved",
            summary="all good",
            checks=[],
            not_covered=[],
        )


def test_report_can_be_stored_as_json():
    report = build_report(7, all_pass())

    stored = json.loads(json.dumps(report.model_dump()))

    assert stored["verdict"] == "checks_passed"
    assert stored["patch_event_id"] == 7
    assert [c["name"] for c in stored["checks"]] == list(CHECK_ORDER)


# ------------------------------------------------------------- check model


def test_small_evidence_is_accepted():
    assert check(RED, "pass", status_code=500).evidence == {"status_code": 500}


def test_large_evidence_is_rejected():
    with pytest.raises(ValidationError):
        check(RED, "pass", text="x" * 4000)


def test_evidence_that_is_not_json_is_rejected():
    with pytest.raises(ValidationError):
        CheckResult(name=RED, result="pass", detail="ok", evidence={"x": {1, 2}})


def test_nan_in_evidence_is_rejected():
    # Postgres JSONB refuses NaN, so it must never get as far as the database.
    with pytest.raises(ValidationError):
        CheckResult(name=RED, result="pass", detail="ok", evidence={"latency": float("nan")})
    with pytest.raises(ValidationError):
        CheckResult(name=RED, result="pass", detail="ok", evidence={"latency": float("inf")})


def test_unknown_check_name_is_rejected():
    with pytest.raises(ValidationError):
        CheckResult(name="restart", result="pass", detail="ok")


def test_unknown_result_is_rejected():
    with pytest.raises(ValidationError):
        CheckResult(name=RED, result="passed", detail="ok")


def test_empty_detail_is_rejected():
    with pytest.raises(ValidationError):
        CheckResult(name=RED, result="pass", detail="   ")


def test_check_cannot_carry_extra_fields():
    with pytest.raises(ValidationError):
        CheckResult(name=RED, result="pass", detail="ok", verdict="checks_passed")