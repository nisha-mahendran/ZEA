from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

# A short piece of text: whitespace trimmed, not empty, not a wall of text.
ShortText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=5, max_length=300)
]

ServiceName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]


class Hypothesis(BaseModel):
    # extra="forbid": if the model adds any field we did not ask for
    # (for example "epistemic_status"), validation fails.
    model_config = ConfigDict(extra="forbid")

    statement: ShortText
    suspected_service: ServiceName
    would_support: list[ShortText] = Field(min_length=1, max_length=4)
    would_disprove: list[ShortText] = Field(min_length=1, max_length=4)


class HypothesisList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hypotheses: list[Hypothesis] = Field(min_length=1, max_length=5)