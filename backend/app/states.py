from enum import Enum


class Phase(str, Enum):
    DETECT = "DETECT"
    GROUP = "GROUP"
    GATHER = "GATHER"
    HYPOTHESIZE = "HYPOTHESIZE"
    INVESTIGATE = "INVESTIGATE"
    EXPERIMENT = "EXPERIMENT"
    DIAGNOSE = "DIAGNOSE"
    REMEDIATE = "REMEDIATE"
    VERIFY = "VERIFY"
    AWAIT_APPROVAL = "AWAIT_APPROVAL"
    RESOLVE = "RESOLVE"
    REPORT = "REPORT"
    ESCALATED = "ESCALATED"


INITIAL_PHASE = Phase.DETECT

ALLOWED_TRANSITIONS = {
    Phase.DETECT: {Phase.GROUP, Phase.ESCALATED},
    Phase.GROUP: {Phase.GATHER, Phase.ESCALATED},
    Phase.GATHER: {Phase.HYPOTHESIZE, Phase.ESCALATED},
    Phase.HYPOTHESIZE: {Phase.INVESTIGATE, Phase.ESCALATED},
    Phase.INVESTIGATE: {Phase.EXPERIMENT, Phase.DIAGNOSE, Phase.HYPOTHESIZE, Phase.ESCALATED},
    Phase.EXPERIMENT: {Phase.INVESTIGATE, Phase.DIAGNOSE, Phase.ESCALATED},
    Phase.DIAGNOSE: {
        Phase.HYPOTHESIZE, Phase.REMEDIATE, Phase.INVESTIGATE, Phase.ESCALATED
    },
    Phase.REMEDIATE: {Phase.HYPOTHESIZE, Phase.VERIFY, Phase.ESCALATED},
    Phase.VERIFY: {Phase.AWAIT_APPROVAL, Phase.REMEDIATE, Phase.ESCALATED},
    Phase.AWAIT_APPROVAL: {
        Phase.DETECT, Phase.RESOLVE, Phase.REMEDIATE, Phase.ESCALATED
    },
    Phase.RESOLVE: {Phase.REPORT},
    Phase.REPORT: set(),
    Phase.ESCALATED: set(),
}


def can_transition(current: Phase, target: Phase) -> bool:
    return target in ALLOWED_TRANSITIONS[current]