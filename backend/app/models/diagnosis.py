from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

ShortText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=5, max_length=500)
]

ServiceName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]

FilePath = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
]

MAX_CITED_LINES = 200


class CodeCitation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: FilePath
    start_line: int = Field(ge=1, le=1_000_000)
    end_line: int = Field(ge=1, le=1_000_000)
    commit: str = Field(pattern=r"^[0-9a-f]{7,40}$")

    @model_validator(mode="after")
    def check_line_range(self):
        if self.end_line < self.start_line:
            raise ValueError("end_line must not be before start_line")
        if self.end_line - self.start_line + 1 > MAX_CITED_LINES:
            raise ValueError(f"a citation may cover at most {MAX_CITED_LINES} lines")
        return self


class Diagnosis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_cause: ShortText
    root_cause_service: ServiceName
    hypothesis_event_id: int = Field(ge=1)
    citations: list[CodeCitation] = Field(min_length=1, max_length=5)
    evidence_for: list[ShortText] = Field(min_length=1, max_length=5)
    evidence_against: list[ShortText] = Field(max_length=5)
    not_checked: list[ShortText] = Field(max_length=5)


class DiagnosisReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diagnosis: Diagnosis | None = None
    insufficient_evidence_reason: ShortText | None = None

    @model_validator(mode="after")
    def exactly_one(self):
        if (self.diagnosis is None) == (self.insufficient_evidence_reason is None):
            raise ValueError(
                "give either a diagnosis or insufficient_evidence_reason, not both or neither"
            )
        return self